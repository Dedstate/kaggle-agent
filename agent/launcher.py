"""Single entry point for the two Kaggle stores, CPU check and interactive chat."""

import shutil
import subprocess
import tempfile
from pathlib import Path

from .inference import CONTEXT, KV_TYPE, REASONING
from .pi import PI_VERSION, configure, preflight
from .server import Server, require_t4, server_env
from .state import import_project, restore, snapshot
from .stores import models, prepare_model, prepare_runtime, unpack_runtime


class Session:
    def __init__(self, work, output, state):
        self.work, self.output, self.state = work, output, state
        self.server = self.term = None

    def stop(self):
        try:
            if self.term:
                self.term.close()
                self.term = None
        finally:
            if self.server:
                self.server.stop()
                self.server = None

    def finish(self):
        self.stop()
        archive = snapshot(self.state, self.output / "exports")
        # Only retire the local workspace after a successful export.
        self.state.rename(self.work / "saved")
        shutil.rmtree(self.work / "runtime")
        return archive


def launch(
    action,
    *,
    archive=None,
    project=None,
    inputs=Path("/kaggle/input"),
    output=Path("/kaggle/working"),
):
    if (archive or project) and action != "chat":
        raise ValueError("PROJECT and RESTORE require chat")
    if archive and project:
        raise ValueError("Choose either RESTORE or PROJECT")
    output.mkdir(parents=True, exist_ok=True)
    if action == "model":
        prepare_model(output / "model")
        print("MODEL READY")
        return
    if action == "runtime":
        prepare_runtime(output / "runtime")
        print("RUNTIME READY")
        return
    if action not in ("chat", "doctor"):
        raise ValueError(action)
    if action == "chat":
        require_t4()
    print(f"Muse Glimmer INT4 + DFlash-2 · {CONTEXT} · {REASONING} · KV {KV_TYPE}")
    work = Path(tempfile.mkdtemp(prefix="ka-"))
    runtime = work / "runtime"
    # Keep a stable working directory across Pi sessions and ZIP restores.
    state = work.parent / "kaggle-agent-oppi" if action == "chat" else work / "probe"
    session = Session(work, output, state)
    try:
        binary = unpack_runtime(inputs, runtime)
        if action == "doctor":
            subprocess.run([binary, "--version"], env=server_env(binary), timeout=30, check=True)
            preflight(*configure(runtime, state, 1))
            print(f"Pi {PI_VERSION} + Oppi READY")
            if any(inputs.rglob("model-v2.json")):
                print("Verified", models(inputs))
            return

        from .tui import KaggleCommTerminalV3

        paths = models(inputs)
        if archive:
            restore(Path(archive), state)
        elif project:
            import_project(Path(project), state)
        elif state.exists():
            print(f"Resuming local workspace: {state}")
        session.server = Server(binary, paths, output / "llama.log")
        config = configure(runtime, state, session.server.port)
        preflight(*config)
        session.server.start()
        session.term = KaggleCommTerminalV3(*config)
        session.term.show()
        return session
    except BaseException:
        session.stop()
        raise
    finally:
        if session.term is None:
            shutil.rmtree(work)
