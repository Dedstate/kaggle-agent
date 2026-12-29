"""Single entry point for the two Kaggle stores, CPU check and interactive chat."""

import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import TYPE_CHECKING

from .inference import CONTEXT, KV_TYPE, REASONING
from .pi import PI_VERSION, configure, preflight
from .profiling import ChatClock, MemoryMonitor
from .server import Server, free_port, require_t4, server_env
from .state import open_workspace, snapshot
from .stores import (
    WEIGHT_CHECKS,
    Runtime,
    find_stores,
    models,
    prepare_model,
    prepare_runtime,
    unpack_runtime,
)
from .timings import inference_times, measure

if TYPE_CHECKING:
    from .tui import KaggleCommTerminalV3

VERSION_TIMEOUT = 30


class Session:
    def __init__(
        self, work: Path, output: Path, state: Path, clock: ChatClock | None = None
    ) -> None:
        self.clock = clock or ChatClock(perf_counter())
        self.times = self.clock.times
        self.monitor: MemoryMonitor | None = None
        self._archive: Path | None = None
        self.work = work
        self.output = output
        self.state = state
        self.server: Server | None = None
        self.term: KaggleCommTerminalV3 | None = None

    def timings(self) -> dict:
        return {
            **self.times,
            **inference_times(self.output / "llama.log"),
            **(self.monitor.stats if self.monitor else {}),
        }

    def stop(self) -> None:
        self.clock.done.set()
        try:
            if self.term is not None:
                self.term.close()
                self.term = None
        finally:
            if self.server is not None:
                self.server.stop()
                self.server = None
            if self.monitor and self.monitor.ident is not None:
                self.monitor.join()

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


def _doctor(inputs: Path, work: Path) -> None:
    times = {}
    runtime, model = find_stores(inputs, optional_model=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        unpack = pool.submit(unpack_runtime, runtime, work / "runtime")
        paths = models(model, times) if model else {}
        binary = unpack.result()
    subprocess.run(
        [binary, "--version"], env=server_env(binary), timeout=VERSION_TIMEOUT, check=True
    )
    config = configure(work / "runtime", work / "probe", 1)
    with measure(times, "pi_preflight"):
        preflight(*config)
    for tool in ("fd", "rg"):
        executable = shutil.which(tool, path=config[2]["PATH"])
        if executable is None:
            print(f"{tool} not found. Rebuild Runtime Store for offline search tools.")
        else:
            subprocess.run(
                [executable, "--version"], env=config[2], timeout=VERSION_TIMEOUT, check=True
            )
    print(f"Pi {PI_VERSION} + Oppi READY")
    if paths:
        print("Verified", paths)


def _start_chat(
    session: Session,
    inputs: Path,
    archive: str | Path | None,
    project: str | Path | None,
    weight_check: str,
    load_mode: str,
    warmup: bool,
    benchmark: str | None,
) -> None:
    from .tui import KaggleCommTerminalV3

    times = session.times
    cancel = Event()
    port = free_port()
    with measure(times, "discovery"):
        root, model = find_stores(inputs)
        runtime = Runtime(root, session.work / "runtime", times, cancel)
    if benchmark:
        if project or archive or session.state.exists():
            raise ValueError("Benchmark needs a fresh workspace without PROJECT or RESTORE")
        session.monitor = MemoryMonitor(session)
        session.monitor.start()

    def timed(name, fn, *args):
        with measure(times, name):
            return fn(*args)

    def start_server():
        binary, paths = server_files.result(), weights.result()
        if cancel.is_set():
            return
        session.server = Server(
            binary,
            paths,
            session.output / "llama.log",
            port=port,
            load_mode=load_mode,
            warmup=warmup,
            trace=bool(benchmark),
        )
        times["server_start_at"] = session.clock.elapsed()
        with measure(times, "server_ready"):
            session.server.start(cancel=cancel)
        times["server_ready_at"] = session.clock.elapsed()

    def prepare_pi():
        agent_files.result()
        workspace.result()
        if cancel.is_set():
            return
        config = configure(runtime.dest, session.state, port)
        with measure(times, "pi_preflight"):
            preflight(*config, cancel=cancel)
        return config

    # Submit prerequisites first. No worker waits for the UI or the kernel thread.
    start = perf_counter()
    with ThreadPoolExecutor(max_workers=6) as pool:
        try:
            server_files = pool.submit(timed, "server_unpack", runtime.unpack_server)
            weights = pool.submit(models, model, times, check=weight_check, cancel=cancel)
            agent_files = pool.submit(timed, "agent_unpack", runtime.unpack_agent)
            workspace = pool.submit(
                timed,
                "workspace",
                open_workspace,
                session.state,
                Path(archive) if archive else None,
                Path(project) if project else None,
            )
            server = pool.submit(start_server)
            pi = pool.submit(prepare_pi)
            unpack = {server_files, agent_files}
            stores = unpack | {weights}
            for job in as_completed(stores | {workspace, server, pi}):
                job.result()
                for pending, key in ((unpack, "runtime_unpack"), (stores, "stores_wall")):
                    if job in pending:
                        pending.remove(job)
                        if not pending:
                            times[key] = round(perf_counter() - start, 4)
        except BaseException:
            # Signal before joining. Only tear down the runtime after all workers exit.
            cancel.set()
            raise

    # A server that became ready before a long project import could have exited since.
    session.server.ensure_running()
    session.term = KaggleCommTerminalV3(*pi.result())
    session.term.clock = session.clock
    session.term.show()
    times["widget_sent_at"] = session.clock.elapsed()
    print(session.timings())


def launch(
    action: str,
    *,
    archive: str | Path | None = None,
    project: str | Path | None = None,
    weight_check: str = "full",
    load_mode: str = "auto",
    warmup: bool = True,
    benchmark: str | None = None,
    cell_start: float | None = None,
    inputs: Path = Path("/kaggle/input"),
    output: Path = Path("/kaggle/working"),
) -> Session | None:
    clock = ChatClock(cell_start if cell_start is not None else perf_counter(), benchmark)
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
        if weight_check not in WEIGHT_CHECKS or benchmark not in (None, "cold", "repeat"):
            raise ValueError("Unknown WEIGHT_CHECK or BENCHMARK")
        if load_mode not in ("auto", "mmap", "none") or type(warmup) is not bool:
            raise ValueError("Unknown LOAD_MODE or WARMUP")
        clock.times.update(load_mode=load_mode, warmup=warmup, cache_label=benchmark)
        with measure(clock.times, "gpu_check"):
            require_t4()
    print(f"Muse Glimmer INT4 + DFlash-2 · {CONTEXT} · {REASONING} · KV {KV_TYPE}")
    if action == "doctor":
        with tempfile.TemporaryDirectory(prefix="ka-") as workdir:
            _doctor(inputs, Path(workdir))
        return None

    work = Path(tempfile.mkdtemp(prefix="ka-"))
    # Pi needs a stable working directory across sessions and ZIP restores.
    session = Session(work, output, work.parent / "kaggle-agent-oppi", clock)
    try:
        _start_chat(session, inputs, archive, project, weight_check, load_mode, warmup, benchmark)
    except BaseException:
        # Interrupting a Kaggle cell must also stop the child processes.
        try:
            session.stop()
        finally:
            shutil.rmtree(work)
        raise
    return session
