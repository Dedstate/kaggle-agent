import unittest

from scripts.throughput import throughput


def report(seconds=60):
    return {
        "revision": "test",
        "models": {"model": "target"},
        "options": {"mode": "coding"},
        "model_revision": "model",
        "llama": "build",
        "node": "version",
        "cases": [
            {"case": "read", "passed": True, "seconds": seconds},
            {"case": "edit", "passed": False, "error": "TimeoutExpired"},
        ],
        "passed": 1,
    }


class Throughput(unittest.TestCase):
    def test_includes_overhead_and_failures(self):
        result = throughput([report(), report(65)], 1800)
        self.assertEqual(
            result,
            {"runs": 2, "passed": 2, "attempted": 4, "gpu_hours": 1, "verified_per_gpu_hour": 2},
        )

    def test_invalid_measurements(self):
        for reports, elapsed in [
            ([], 90),
            ([report()], 0),
            ([report()], float("nan")),
            ([report()], 59),
            ([report(), report()], 200),
            ([report(), dict(report(), options={"mode": "read_only"})], 200),
            ([dict(report(), passed=2)], 200),
        ]:
            with self.subTest(elapsed=elapsed), self.assertRaises(ValueError):
                throughput(reports, elapsed)
