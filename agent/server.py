"""One private llama-server, scoped to this kernel."""

import json
import os
import socket
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from .inference import ALIAS, CONTEXT, KV_TYPE, MAX_TOKENS, REASONING

LOCAL = build_opener(ProxyHandler({}))
API_TIMEOUT = 5
GPU_QUERY_TIMEOUT = 10
STARTUP_TIMEOUT = 420
POLL_INTERVAL = 0.5
SHUTDOWN_TIMEOUT = 12
LOG_TAIL_CHARS = 2500


def api(port: int, path: str) -> dict:
    with LOCAL.open(f"http://127.0.0.1:{port}/{path}", timeout=API_TIMEOUT) as response:
        return json.load(response)


def command(binary: str | Path, paths: Mapping[str, Path | str], port: int) -> list[str]:
    return [
        str(binary),
        "--model", str(paths["model"]),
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


class Server:
    def __init__(self, binary: Path, paths: Mapping[str, Path | str], log: Path) -> None:
        self.binary, self.paths, self.log = binary, paths, log
        self.proc: subprocess.Popen | None = None
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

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

    def start(self, timeout: float = STARTUP_TIMEOUT) -> None:
        if self.proc is not None:
            raise RuntimeError("Already started")
        env = server_env(self.binary)
        with self.log.open("wb") as f:
            self.proc = subprocess.Popen(
                command(self.binary, self.paths, self.port),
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
                time.sleep(POLL_INTERVAL)
            tail = self.log.read_text(errors="replace")[-LOG_TAIL_CHARS:]
            raise RuntimeError(f"llama-server startup failed\n{tail}")
        except BaseException:
            self.stop()
            raise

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
