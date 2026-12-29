"""One private llama-server, scoped to this kernel."""

import json
import os
import socket
import subprocess
import time
from collections.abc import Mapping
from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event
from urllib.request import ProxyHandler, build_opener

from .inference import ALIAS, CONTEXT, KV_TYPE, MAX_TOKENS, REASONING

LOCAL = build_opener(ProxyHandler({}))
API_TIMEOUT = 5
GPU_QUERY_TIMEOUT = 10
STARTUP_TIMEOUT = 420
POLL_INTERVAL = 0.2
SHUTDOWN_TIMEOUT = 12
LOG_TAIL_CHARS = 2500


def api(port: int, path: str) -> dict:
    with LOCAL.open(f"http://127.0.0.1:{port}/{path}", timeout=API_TIMEOUT) as response:
        return json.load(response)


def command(
    binary: str | Path,
    paths: Mapping[str, Path | str],
    port: int,
    *,
    load_mode: str = "auto",
    warmup: bool = True,
    trace: bool = False,
) -> list[str]:
    if load_mode not in ("auto", "mmap", "none") or type(warmup) is not bool:
        raise ValueError("Expected load_mode auto/mmap/none and boolean warmup")
    return [
        str(binary),
        "--model", str(paths["model"]),
        "--load-mode", load_mode,
        *([] if warmup else ["--no-warmup"]),
        *(["--verbosity", "4"] if trace else []),
        "--alias", ALIAS,
        "--host", "127.0.0.1",
        "--port", str(port),
        "--ctx-size", str(CONTEXT),
        "--predict", str(MAX_TOKENS),
        "--parallel", "1",
        "--no-webui", "--jinja",
        "--fit", "off",
        "--batch-size", "512",
        "--ubatch-size", "256",
        "--temp", "1.0",
        "--top-p", "0.95",
        "--top-k", "64",
        "--min-p", "0",
        "--reasoning-effort", REASONING,
        "--reasoning-format", "deepseek",  # OpenAI reasoning_content for Pi
        "--cache-type-k", KV_TYPE,
        "--cache-type-v", KV_TYPE,
        "--flash-attn", "on",
        "--n-gpu-layers", "all",
        "--split-mode", "layer",
        "--tensor-split", "1,1",
        "--spec-draft-model", str(paths["draft"]),
        "--spec-type", "draft-dflash2",
        "--spec-draft-n-max", "15",
        "--spec-draft-ngl", "all",
        "--spec-draft-type-k", KV_TYPE,
        "--spec-draft-type-v", KV_TYPE,
    ]  # fmt: skip


def server_env(binary: Path) -> dict[str, str]:
    libs = [binary.parent, *binary.parent.parent.glob("cudart-*")]
    env = {k: os.environ[k] for k in ("PATH", "HOME", "CUDA_VISIBLE_DEVICES") if k in os.environ}
    env["LD_LIBRARY_PATH"] = os.pathsep.join(
        [*map(str, libs), os.environ.get("LD_LIBRARY_PATH", "")]
    ).rstrip(":")
    return env


def require_t4() -> None:
    names = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
        text=True,
        timeout=GPU_QUERY_TIMEOUT,
    ).splitlines()
    if len(names) != 2 or not all("T4" in name for name in names):
        raise RuntimeError(f"Select 2 × T4 in Kaggle. Found {names}")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    def __init__(
        self,
        binary: Path,
        paths: Mapping[str, Path | str],
        log: Path,
        *,
        port: int | None = None,
        load_mode: str = "auto",
        warmup: bool = True,
        trace: bool = False,
    ) -> None:
        self.binary, self.paths, self.log = binary, paths, log
        self.proc: subprocess.Popen | None = None
        self.port = port or free_port()
        self.argv = command(
            binary, paths, self.port, load_mode=load_mode, warmup=warmup, trace=trace
        )

    def _ready(self) -> bool:
        try:
            if api(self.port, "health")["status"] != "ok":
                return False
            models = api(self.port, "v1/models")["data"]
        except OSError:
            # llama-server may refuse connections or return HTTP 503 while loading weights.
            return False
        if ALIAS not in [row["id"] for row in models]:
            raise RuntimeError("Unexpected server model")
        return True

    def start(self, timeout: float = STARTUP_TIMEOUT, *, cancel: Event | None = None) -> None:
        if self.proc is not None:
            raise RuntimeError("Already started")
        env = server_env(self.binary)
        with self.log.open("wb") as f:
            self.proc = subprocess.Popen(
                self.argv,
                env=env,
                stdout=f,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        try:
            deadline = time.monotonic() + timeout
            while self.proc.poll() is None and time.monotonic() < deadline:
                if self._ready():
                    return
                if cancel is None:
                    time.sleep(POLL_INTERVAL)
                elif cancel.wait(POLL_INTERVAL):
                    raise CancelledError()
            tail = self.log.read_text(errors="replace")[-LOG_TAIL_CHARS:]
            raise RuntimeError(f"llama-server startup failed\n{tail}")
        except BaseException:
            self.stop()
            raise

    def ensure_running(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            raise RuntimeError(f"llama-server exited during startup. Check {self.log}")

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=SHUTDOWN_TIMEOUT)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc = None
