import unittest

from benchmark import percentile, run_workload, synthetic_batch


class BenchmarkTests(unittest.TestCase):
    def test_nearest_rank_percentiles(self):
        values = list(range(1, 101))
        self.assertEqual(percentile(values, 0.50), 50)
        self.assertEqual(percentile(values, 0.95), 95)
        self.assertEqual(percentile(values, 0.99), 99)

    def test_warmup_excluded_and_failures_counted(self):
        def operation(sequence):
            if sequence in (0, 3):
                raise TimeoutError

        result = run_workload(operation, samples=5, warmup=2, concurrency=3)
        self.assertEqual(result["successful_samples"], 4)
        self.assertEqual(result["warmup_failures"], 1)
        self.assertEqual(result["failures_by_type"], {"TimeoutError": 1})
        self.assertIsNotNone(result["latency_ms"]["p95"])

    def test_all_failures_have_no_latency_percentile(self):
        def operation(_sequence):
            raise ValueError

        result = run_workload(operation, samples=2, warmup=0, concurrency=1)
        self.assertEqual(result["successful_samples_per_second"], 0)
        self.assertIsNone(result["latency_ms"]["p95"])

    def test_batch_is_reproducible_and_varies_by_sequence(self):
        self.assertEqual(synthetic_batch(3, 5), synthetic_batch(3, 5))
        self.assertNotEqual(synthetic_batch(3, 5), synthetic_batch(3, 6))
