"""Measure the first Pi turn at the kernel side of the chat bridge."""

import subprocess
from pathlib import Path
from threading import Event, Thread
from time import perf_counter

PROMPT = "What is 317 + 29? Reply with only the decimal answer. Do not use tools."


class ChatClock:
    def __init__(self, start: float, benchmark: str | None = None):
        self.start = start
        self.benchmark = benchmark
        self.times = {}
        self.done = Event()

    def elapsed(self) -> float:
        return round(perf_counter() - self.start, 4)

    def submitted(self) -> None:
        self.times.setdefault("prompt_at", self.elapsed())

    def observe(self, event: dict) -> bool:
        """Return True once to request the explicit benchmark prompt on an empty chat."""
        if self.done.is_set():
            return False
        kind = event["kind"]
        t = self.times
        now = self.elapsed()
        if kind == "ready" and "chat_ready_at" not in t:
            t["chat_ready_at"] = now
            if self.benchmark:
                if event.get("rows") or "prompt_at" in t:
                    t["turn_status"] = "nonempty"
                    self.done.set()
                    return False
                t["benchmark_prompt"] = PROMPT
                return True
        if kind == "busy":
            t.setdefault("agent_start_at", now)
        if "prompt_at" not in t:
            if self.benchmark and kind in ("exit", "disconnect"):
                t["turn_status"] = kind
                self.done.set()
            return False
        if kind in ("delta", "thinking_delta") and event.get("text"):
            # A delta may contain multiple tokens. Do not treat reasoning as answer text.
            t.setdefault("first_delta_at", now)
            if kind == "thinking_delta":
                t.setdefault("first_reasoning_at", now)
            if kind == "delta" and "first_answer_at" not in t:
                t["first_answer_at"] = now
                t["prompt_to_answer"] = round(now - t["prompt_at"], 4)
        if kind == "tool":
            t["used_tools"] = True
        if kind == "message" and event.get("row", {}).get("error"):
            t["turn_status"] = "error"
        if kind in ("idle", "exit", "rejected", "disconnect", "ready"):
            t["turn_end_at"] = now
            status = kind
            if kind == "idle":
                status = "aborted" if event.get("aborted") else "complete"
            t.setdefault("turn_status", status)
            self.done.set()
        return False


class MemoryMonitor(Thread):
    """Optional one-second samples. Device totals include other GPU clients."""

    def __init__(self, session):
        super().__init__(daemon=True)
        self.session = session
        self.stats = {"memory_samples": 0}

    def sample(self) -> None:
        data = self.stats.copy()
        server = self.session.server
        proc = server.proc if server else None
        if proc:
            try:
                status = Path(f"/proc/{proc.pid}/status").read_text()
                for line in status.splitlines():
                    if line.startswith("VmHWM:"):
                        data["server_peak_rss_mib"] = int(line.split()[1]) / 1024
            except OSError:
                pass
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                available = int(line.split()[1]) / 1024
                data.setdefault("initial_available_mib", available)
                data["min_available_mib"] = min(available, data.get("min_available_mib", available))
        rows = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=index,name,driver_version,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        ).splitlines()
        for row in rows:
            index, name, driver, used, total = map(str.strip, row.split(","))
            key = f"gpu{index}"
            data.setdefault(
                key, dict(name=name, driver=driver, initial_mib=int(used), total_mib=int(total))
            )
            peak = key + "_peak_mib"
            data[peak] = max(int(used), data.get(peak, 0))
        data["memory_samples"] += 1
        self.stats = data

    def run(self) -> None:
        done = self.session.clock.done
        while not done.is_set() and self.session.clock.elapsed() < 1800:
            try:
                self.sample()
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                self.stats["sampling_error"] = str(exc)
                return
            if done.wait(1):
                return
