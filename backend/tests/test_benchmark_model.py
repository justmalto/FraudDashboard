from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmark_model import evaluate, labeled_holdout, operating_point
from decisions import FEATURES

try:
    import numpy as np
    import pandas as pd
    import sklearn
except ImportError:
    pd = None


@unittest.skipIf(pd is None, "model benchmark dependencies are unavailable")
class ModelBenchmarkTests(unittest.TestCase):
    def test_operating_point_reports_fraud_and_review_workload(self):
        result = operating_point([0, 1, 0, 1, 0], [0, 1, 1, 0, 0])
        self.assertEqual(result["precision"], 0.5)
        self.assertEqual(result["recall"], 0.5)
        self.assertAlmostEqual(result["false_positive_rate"], 1 / 3)
        self.assertEqual(result["alert_rate"], 0.4)

    def test_holdout_rejects_single_class_and_reorders_features(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "holdout.csv"
            frame = pd.DataFrame({column: [0, 1] for column in reversed(FEATURES)})
            frame.assign(fraud=0).to_csv(path, index=False)
            with self.assertRaises(ValueError):
                labeled_holdout(path, "fraud")
            frame.assign(fraud=[0, 1]).to_csv(path, index=False)
            features, labels = labeled_holdout(path, "fraud")
            self.assertEqual(tuple(features.columns), FEATURES)
            self.assertEqual(list(labels), [0, 1])

    def test_quality_compares_ranking_to_holdout_prevalence(self):
        class Model:
            def predict_proba(self, _features):
                return np.array([[0.9, 0.1], [0.8, 0.2], [0.3, 0.7], [0.7, 0.3]])

            def predict(self, _features):
                return [0, 0, 1, 0]

        with TemporaryDirectory() as directory:
            path = Path(directory) / "holdout.csv"
            pd.DataFrame({column: [0, 1, 2, 3] for column in FEATURES}).assign(
                fraud=[0, 0, 1, 0]
            ).to_csv(path, index=False)
            result = evaluate(Model(), path, "fraud")

        self.assertEqual(result["average_precision"], 1)
        self.assertEqual(result["constant_score_baseline_average_precision"], 0.25)
        self.assertEqual(result["average_precision_lift"], 4)
        self.assertEqual(result["deployed_operating_point"]["recall"], 1)
