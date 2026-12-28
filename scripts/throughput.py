"""Aggregate comparable Kaggle Mini-Eval reports over the full 2×T4 allocation."""

import argparse
import json
import math
from pathlib import Path


def throughput(reports, seconds):
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Provide positive elapsed seconds for all sessions")
    profile = None
    seen = set()
    passed = attempted = 0
    busy = 0.0
    for report in reports:
        fingerprint = json.dumps(report, sort_keys=True)
        if fingerprint in seen:
            raise ValueError("Duplicate report")
        seen.add(fingerprint)
        cases = report["cases"]
        names = sorted(row["case"] for row in cases)
        if not names or len(set(names)) != len(names):
            raise ValueError("Expected distinct cases")
        config = (
            names,
            report["revision"],
            report["models"],
            report["options"],
            report["model_revision"],
            report["llama"],
            report["node"],
        )
        if profile is not None and config != profile:
            raise ValueError("Use one revision, profile, model pair and case set per measurement")
        profile = config
        successes = 0
        for row in cases:
            if type(row["passed"]) is not bool:
                raise ValueError("Invalid pass flag")
            if row["passed"] and "error" in row:
                raise ValueError("A failed call cannot count as a solution")
            duration = row.get("seconds", 0)
            if not math.isfinite(duration) or duration < 0:
                raise ValueError("Invalid case duration")
            busy += duration
            successes += row["passed"]
        if successes != report["passed"]:
            raise ValueError("Inconsistent pass count")
        passed += successes
        attempted += len(cases)
    if not attempted or busy > seconds:
        raise ValueError("Provide reports and include the entire run in elapsed seconds")
    hours = 2 * seconds / 3600
    return {
        "runs": len(seen),
        "passed": passed,
        "attempted": attempted,
        "gpu_hours": hours,
        "verified_per_gpu_hour": passed / hours,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seconds",
        type=float,
        required=True,
        help="Total wall seconds with both GPUs allocated, including failed runs",
    )
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                throughput((json.loads(p.read_text()) for p in args.reports), args.seconds),
                indent=2,
            )
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
