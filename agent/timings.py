"""Elapsed seconds. Missing llama.cpp log boundaries stay unknown."""

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def measure(times: dict, name: str) -> Iterator[None]:
    start = time.perf_counter()
    yield
    times[name] = round(time.perf_counter() - start, 4)
    print(f"{name}: {times[name]:.4f} s", flush=True)


def inference_times(log: Path) -> dict:
    # b13735 common/log.cpp uses minutes.seconds.milliseconds.microseconds.
    timings = {"model_load": None, "dflash_init": None, "first_prefill": None}
    target = draft = None
    dflash = False
    if not log.exists():
        return timings
    with log.open(errors="replace") as stream:
        for line in stream:
            if match := re.search(
                r"prompt eval time\s*=\s*(\d+(?:\.\d+)?) ms /\s*(\d+) tokens", line
            ):
                timings["first_prefill"] = float(match[1]) / 1000
                timings["prefill_tokens"] = int(match[2])
                break
            if match := re.match(r"(\d+)\.(\d{2})\.(\d{3})\.(\d{3}) ", line):
                m, s, ms, us = map(int, match.groups())
                stamp = (60 * m + s) * 1_000_000 + ms * 1000 + us
                if "loading model '" in line and target is None:
                    target = stamp
                elif "loading draft model '" in line and draft is None:
                    draft = stamp
                    if target is not None and draft >= target:
                        timings["model_load"] = (draft - target) / 1e6
                elif "adding speculative implementation 'draft-dflash2'" in line:
                    dflash = True
                elif (
                    "prompt sharing between slots" in line
                    and dflash
                    and draft is not None
                    and timings["dflash_init"] is None
                    and stamp >= draft
                ):
                    timings["dflash_init"] = (stamp - draft) / 1e6
    return timings
