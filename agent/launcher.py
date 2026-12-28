"""Single entry point for the two Kaggle stores, CPU check and interactive chat."""

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from .inference import CONTEXT, KV_TYPE, REASONING
from .pi import PI_VERSION, configure, preflight
from .server import Server, require_t4, server_env
from .state import import_project, restore, snapshot
from .stores import MODEL_MANIFEST, models, prepare_model, prepare_runtime, unpack_runtime

if TYPE_CHECKING:
    from .tui import KaggleCommTerminalV3

VERSION_TIMEOUT = 30


class Session:
    def __init__(self, work: Path, output: Path, state: Path) -> None:
        self.work = work
        self.output = output
        self.state = state
        self.server: Server | None = None
        self.term: KaggleCommTerminalV3 | None = None

    def stop(self) -> None:
        try:
            if self.term is not None:
                self.term.close()
                self.term = None
        finally:
            if self.server is not None:
                self.server.stop()
                self.server = None

    def finish(self) -> Path:
        self.stop()
        archive = snapshot(self.state, self.output / "exports")
        # A failed export must leave the workspace available for a retry.
        self.state.rename(self.work / "saved")
        shutil.rmtree(self.work / "runtime")
        return archive


def _doctor(inputs: Path, work: Path) -> None:
    runtime = work / "runtime"
    binary = unpack_runtime(inputs, runtime)
    subprocess.run(
        [binary, "--version"], env=server_env(binary), timeout=VERSION_TIMEOUT, check=True
    )
    preflight(*configure(runtime, work / "probe", 1))
    print(f"Pi {PI_VERSION} + Oppi READY")
    if any(inputs.rglob(MODEL_MANIFEST)):
        print("Verified", models(inputs))


def _start_chat(
    session: Session, inputs: Path, archive: str | Path | None, project: str | Path | None
) -> None:
    runtime = session.work / "runtime"
    binary = unpack_runtime(inputs, runtime)

    # Store preparation and doctor also run outside IPython.
    from .tui import KaggleCommTerminalV3

    paths = models(inputs)
    if archive:
        restore(Path(archive), session.state)
    elif project:
        import_project(Path(project), session.state)
    elif session.state.exists():
        print(f"Resuming local workspace: {session.state}")

    session.server = Server(binary, paths, session.output / "llama.log")
    config = configure(runtime, session.state, session.server.port)
    preflight(*config)
    session.server.start()
    session.term = KaggleCommTerminalV3(*config)
    session.term.show()


def launch(
    action: str,
    *,
    archive: str | Path | None = None,
    project: str | Path | None = None,
    inputs: Path = Path("/kaggle/input"),
    output: Path = Path("/kaggle/working"),
) -> Session | None:
    if (archive or project) and action != "chat":
        raise ValueError("PROJECT and RESTORE require chat")
    if archive and project:
        raise ValueError("Choose either RESTORE or PROJECT")
    output.mkdir(parents=True, exist_ok=True)
    if action == "model":
        prepare_model(output / "model")
        print("MODEL READY")
        return None
    if action == "runtime":
        prepare_runtime(output / "runtime")
        print("RUNTIME READY")
        return None
    if action not in ("chat", "doctor"):
        raise ValueError(action)
    if action == "chat":
        require_t4()
    print(f"Muse Glimmer INT4 + DFlash-2 · {CONTEXT} · {REASONING} · KV {KV_TYPE}")
    if action == "doctor":
        with tempfile.TemporaryDirectory(prefix="ka-") as workdir:
            _doctor(inputs, Path(workdir))
        return None

    work = Path(tempfile.mkdtemp(prefix="ka-"))
    # Pi needs a stable working directory across sessions and ZIP restores.
    session = Session(work, output, work.parent / "kaggle-agent-oppi")
    try:
        _start_chat(session, inputs, archive, project)
    except BaseException:
        # Interrupting a Kaggle cell must also stop the child processes.
        session.stop()
        shutil.rmtree(work)
        raise
    return session
