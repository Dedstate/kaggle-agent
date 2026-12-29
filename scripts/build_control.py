"""Instrument the pre-optimization main for a paired Kaggle comparison."""

import io
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from release import ROOT, build

BASE = "89fbcbe0c1af762aea5d537c34a980229976d4d0"


def control(dest: Path) -> None:
    data = subprocess.check_output(
        [
            "git",
            "archive",
            "--format=zip",
            BASE,
            "agent",
            "notebooks",
            "vendor",
            "LICENSE",
            "package.json",
            "package-lock.json",
        ],
        cwd=ROOT,
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            archive.extractall(root)
        # Keep the original loader, Pi preflight, server, flags and scheduling.
        # The new bridge adds the same event timestamps and fixed prompt as the candidate.
        for name in ("tui.py", "timings.py", "profiling.py"):
            shutil.copyfile(ROOT / "agent" / name, root / "agent" / name)
        notebook = root / "notebooks/Kaggle_Launcher.ipynb"
        nb = json.loads(notebook.read_text())
        intro, config, bootstrap, chat = nb["cells"][:4]
        intro["source"] = [
            "# Kaggle Agent · startup control (89fbcbe with timing probes)\n\n",
            "Use a private notebook with Secrets disabled, the original Runtime v3 and Model v2. "
            "Choose two T4s. Set BENCHMARK to `cold` or `repeat` to send one arithmetic prompt "
            "through Pi. Run the first three code cells. See [the protocol]"
            "(https://github.com/Dedstate/kaggle-agent/blob/main/docs/STARTUP.md).",
        ]
        config["source"] = [
            config["source"][0],
            'BENCHMARK = None  # "cold" or "repeat"\n',
            'ACTION = "chat"\n',
        ]
        bootstrap["source"] += [
            "from agent import launcher, server\n",
            "from agent.profiling import ChatClock, MemoryMonitor\n",
            "from unittest.mock import patch\n",
            "_base_command = server.command\n",
            "_base_start = launcher._start_chat\n",
            "_base_session = launcher.Session\n",
        ]
        chat["source"] = """_cell_start = perf_counter()
if globals().get("session") is not None or REF != "embedded" or BENCHMARK not in ("cold", "repeat"):
    raise ValueError("Use embedded, close any active session and select a benchmark label")

class ControlSession(_base_session):
    def __init__(self, *args):
        super().__init__(*args)
        self.clock = ChatClock(_cell_start, BENCHMARK)
        self.times = self.clock.times
        self.times.update(revision=REVISION, code_load=_code_seconds, cache_label=BENCHMARK,
                          weight_check="full", load_mode="auto", warmup=True)
        self.monitor = MemoryMonitor(self)

    def timings(self):
        return {**super().timings(), **self.monitor.stats}

    def stop(self):
        self.clock.done.set()
        super().stop()
        if self.monitor.ident is not None:
            self.monitor.join()

def measured_start(app, *args):
    if app.state.exists():
        raise ValueError("Use a fresh workspace")
    app.monitor.start()
    _base_start(app, *args)
    app.term.clock = app.clock

def traced_command(*args):
    return [*_base_command(*args), "--verbosity", "4"]

with (patch.object(launcher, "Session", ControlSession),
      patch.object(launcher, "_start_chat", measured_start),
      patch.object(server, "command", traced_command)):
    session = launch("chat")
""".splitlines(True)
        notebook.write_text(json.dumps(nb))
        build(dest, root=root, revision=BASE + "+probes")


if __name__ == "__main__":
    control(Path(sys.argv[1]))
