"""Single entry point for the two Kaggle stores, CPU check and interactive chat."""

import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

from .inference import CONTEXT, KV_TYPE, REASONING
from .pi import PI_VERSION, configure, preflight
from .server import Server, require_t4, server_env
from .state import open_workspace, snapshot
from .stores import find_stores, models, prepare_model, prepare_runtime, unpack_runtime
from .timings import inference_times, measure

if TYPE_CHECKING:
    from .tui import KaggleCommTerminalV3

VERSION_TIMEOUT = 30


class Session:
    def __init__(self, work: Path, output: Path, state: Path) -> None:
        self.times = {}
        self._archive: Path | None = None
        self.work = work
        self.output = output
        self.state = state
        self.server: Server | None = None
        self.term: KaggleCommTerminalV3 | None = None

    def timings(self) -> dict:
        return {**self.times, **inference_times(self.output / "llama.log")}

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
        saved = self.work / "saved"
        if not saved.exists():
            # A failed export leaves the workspace available for a retry.
            self._archive = snapshot(self.state, self.output / "exports")
            self.state.rename(saved)
        # A cell can also be interrupted after the rename, while removing the runtime.
        runtime = self.work / "runtime"
        if runtime.exists():
            shutil.rmtree(runtime)
        if self._archive is None:
            raise RuntimeError(f"Workspace already moved to {saved}")
        return self._archive


def _prepare(
    inputs: Path, work: Path, times: dict, *, doctor: bool = False
) -> tuple[Path, dict[str, Path]]:
    runtime, model = find_stores(inputs, optional_model=doctor)
    # Only read the immutable inputs in parallel. No process may use unverified weights.
    with measure(times, "stores_wall"), ThreadPoolExecutor(max_workers=1) as pool:
        check = pool.submit(models, model, times) if model else None
        with measure(times, "runtime_unpack"):
            binary = unpack_runtime(runtime, work / "runtime")
        paths = check.result() if check else {}
    return binary, paths


def _doctor(inputs: Path, work: Path) -> None:
    times = {}
    binary, paths = _prepare(inputs, work, times, doctor=True)
    subprocess.run(
        [binary, "--version"], env=server_env(binary), timeout=VERSION_TIMEOUT, check=True
    )
    with measure(times, "pi_preflight"):
        preflight(*configure(work / "runtime", work / "probe", 1))
    print(f"Pi {PI_VERSION} + Oppi READY")
    if paths:
        print("Verified", paths)


def _start_chat(
    session: Session, inputs: Path, archive: str | Path | None, project: str | Path | None
) -> None:
    from .tui import KaggleCommTerminalV3

    binary, paths = _prepare(inputs, session.work, session.times)
    open_workspace(
        session.state, Path(archive) if archive else None, Path(project) if project else None
    )
    session.server = Server(binary, paths, session.output / "llama.log")
    config = configure(session.work / "runtime", session.state, session.server.port)
    with measure(session.times, "pi_preflight"):
        preflight(*config)
    with measure(session.times, "server_ready"):
        session.server.start()
    print(session.timings())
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
