"""Benchmark shipped XGBoost inference or evaluate a labeled holdout CSV."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import platform

from benchmark import positive_int, run_workload, synthetic_batch
from decisions import FEATURES


def sha256(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def labeled_holdout(path, label_column):
    import numpy as np
    import pandas as pd

    if label_column in FEATURES:
        raise ValueError("The label column must be separate from the model features")
    frame = pd.read_csv(path)
    required = [*FEATURES, label_column]
    missing = sorted(set(required).difference(frame.columns))
    if missing:
        raise ValueError(f"Missing required CSV columns: {', '.join(missing)}")
    features = frame.loc[:, list(FEATURES)].apply(pd.to_numeric, errors="raise")
    if not np.isfinite(features.to_numpy()).all():
        raise ValueError("Feature values must be finite")
    labels = pd.to_numeric(frame[label_column], errors="raise")
    if set(labels.unique()) != {0, 1}:
        raise ValueError("Label column must contain both fraud (1) and legitimate (0) rows")
    return features, labels.astype(int)


def operating_point(labels, decisions):
    from sklearn.metrics import confusion_matrix

    tn, fp, fn, tp = map(int, confusion_matrix(labels, decisions, labels=[0, 1]).ravel())
    return {
        "true_negative": tn,
        "false_positive": fp,
        "false_negative": fn,
        "true_positive": tp,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn),
        "false_positive_rate": fp / (fp + tn),
        "alert_rate": (tp + fp) / (tn + fp + fn + tp),
    }


def evaluate(model, path, label_column):
    from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

    features, labels = labeled_holdout(path, label_column)
    probabilities = model.predict_proba(features)[:, 1]
    decisions = model.predict(features)
    prevalence = float(labels.mean())
    average_precision = float(average_precision_score(labels, probabilities))
    return {
        "dataset_sha256": sha256(path),
        "transactions": len(labels),
        "fraud_transactions": int(labels.sum()),
        "fraud_prevalence": prevalence,
        "constant_score_baseline_average_precision": prevalence,
        "average_precision": average_precision,
        "average_precision_lift": average_precision / prevalence,
        "roc_auc": float(roc_auc_score(labels, probabilities)),
        "brier_score": float(brier_score_loss(labels, probabilities)),
        "prevalence_baseline_brier_score": prevalence * (1 - prevalence),
        "deployed_operating_point": operating_point(labels, decisions),
    }


def benchmark_inference(model, args):
    import pandas as pd

    # Build input frames before timing. Cycle through seeded batches to bound memory.
    fixtures = [
        pd.DataFrame(synthetic_batch(args.batch_size, sequence), columns=FEATURES)
        for sequence in range(min(32, args.warmup + args.samples))
    ]

    def predict(sequence):
        model.predict(fixtures[sequence % len(fixtures)])

    result = run_workload(predict, args.samples, args.warmup, args.concurrency)
    result.update(
        transactions_per_batch=args.batch_size,
        transactions=int(result["successful_samples"]) * args.batch_size,
        transactions_per_second=result["successful_samples_per_second"] * args.batch_size,
        fixture_batches=len(fixtures),
        fixture_seed_start=42,
        concurrency=args.concurrency,
        model_threads=args.model_threads,
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=Path(__file__).with_name("xgboost.pkl"))
    modes = parser.add_subparsers(dest="mode", required=True)
    inference = modes.add_parser("inference", help="Time the deployed predict call")
    inference.add_argument("--batch-size", type=positive_int, default=20)
    inference.add_argument("--samples", type=positive_int, default=500)
    inference.add_argument("--warmup", type=int, default=50)
    inference.add_argument("--concurrency", type=positive_int, default=1)
    inference.add_argument("--model-threads", type=positive_int, default=1)
    quality = modes.add_parser("quality", help="Evaluate a previously untouched labeled CSV")
    quality.add_argument("holdout", type=Path)
    quality.add_argument("--label-column", default="fraud")
    args = parser.parse_args()

    if args.mode == "inference" and args.warmup < 0:
        parser.error("--warmup must be non-negative")

    try:
        import joblib
        import xgboost
        from xgboost.core import XGBoostError
    except ImportError as exc:
        parser.exit(1, f"Model benchmark dependencies are missing: {exc}\n")

    try:
        model = joblib.load(args.model)
        if list(model.classes_) != [0, 1]:
            raise ValueError("Expected a binary model with classes [0, 1]")
        if args.mode == "inference":
            model.set_params(n_jobs=args.model_threads)
            result = benchmark_inference(model, args)
        else:
            result = evaluate(model, args.holdout, args.label_column)
        result.update(
            mode=args.mode,
            model_sha256=sha256(args.model),
            model_type=type(model).__name__,
            xgboost_version=xgboost.__version__,
            python=platform.python_version(),
            machine=platform.machine(),
        )
    except (ImportError, OSError, ValueError, XGBoostError) as exc:
        parser.exit(1, f"Model benchmark failed: {exc}\n")

    print(json.dumps(result, indent=2, allow_nan=False))
    if args.mode == "inference":
        return int(result["successful_samples"] != args.samples or result["warmup_failures"] > 0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
