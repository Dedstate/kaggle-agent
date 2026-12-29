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
    stamps = {}
    role = None
    if not log.exists():
        return timings
    with log.open(errors="replace") as stream:
        for line in stream:
            if match := re.search(r"prompt eval time\s*=\s*([\d.]+) ms /\s*(\d+) tokens", line):
                if timings["first_prefill"] is not None:
                    break
                timings["first_prefill"] = float(match[1]) / 1000
                timings["prefill_tokens"] = int(match[2])
                continue
            if timings["first_prefill"] is not None:
                if match := re.search(
                    r"draft acceptance = .*?\(\s*(\d+) accepted /\s*(\d+) generated", line
                ):
                    timings["draft_accepted"], timings["draft_generated"] = map(int, match.groups())
                    break
                if match := re.search(r"eval time\s*=.*?([\d.]+) tokens per second", line):
                    timings["decode_tps"] = float(match[1])
                continue
            match = re.match(r"(\d+)\.(\d{2})\.(\d{3})\.(\d{3}) ", line)
            if not match:
                continue
            m, s, ms, us = map(int, match.groups())
            stamp = (60 * m + s) * 1_000_000 + ms * 1000 + us
            if "loading model '" in line:
                role = "target"
                stamps.setdefault(role, stamp)
            elif "loading draft model '" in line:
                role = "draft"
                stamps.setdefault(role, stamp)
            elif "adding speculative implementation 'draft-dflash2'" in line:
                stamps.setdefault("dflash", stamp)
            elif "prompt sharing between slots" in line and "dflash" in stamps:
                stamps.setdefault("slots", stamp)
            elif "warming up the model with an empty run" in line:
                stamps.setdefault("warmup", stamp)
            elif role and "slots" not in stamps:
                if "loading model tensors" in line:
                    stamps.setdefault(role + "_tensors", stamp)
                    if match := re.search(r"load_mode = ([^)]+)", line):
                        timings.setdefault(role + "_load_mode", match[1])
                elif "constructing llama_context" in line:
                    stamps.setdefault(role + "_context", stamp)
                elif match := re.search(r"reserve took ([\d.]+) ms", line):
                    timings.setdefault(role + "_reserve", float(match[1]) / 1000)
                elif match := re.search(
                    r"(\S+)\s+(model|KV|compute|output) buffer size =\s*([\d.]+) MiB", line
                ):
                    device, kind, size = match.groups()
                    timings.setdefault("buffers_mib", []).append([role, device, kind, float(size)])

    for name, begin, end in (
        ("model_load", "target", "draft"),
        ("dflash_init", "draft", "slots"),
        ("target_tensor_to_context", "target_tensors", "target_context"),
        ("draft_tensor_to_context", "draft_tensors", "draft_context"),
        ("warmup_to_draft", "warmup", "draft"),
        ("dflash_to_slots", "dflash", "slots"),
    ):
        if begin in stamps and end in stamps and stamps[begin] <= stamps[end]:
            timings[name] = (stamps[end] - stamps[begin]) / 1e6
    return timings
