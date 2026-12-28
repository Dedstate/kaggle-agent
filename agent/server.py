"""One private llama-server, scoped to this kernel."""

import json
import os
import socket
import subprocess
import time
from urllib.request import ProxyHandler, Request, build_opener

from .inference import Inference
from .pi import ALIAS

LOCAL = build_opener(ProxyHandler({}))


def api(port, path, body=None, timeout=5):
    req = Request(
        f"http://127.0.0.1:{port}/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with LOCAL.open(req, timeout=timeout) as response:
        return response.read().decode()


def metrics(port):
    result = {}
    for line in api(port, "metrics").splitlines():
        if line.startswith("llamacpp:spec_decode_num_") and "{" not in line:
            key, value = line.split()[:2]
            result[key.split("num_", 1)[1]] = float(value)
    return result


def command(binary, paths, port, gpu=True, inference=None):
    profile = Inference(**(inference or {}))
    args = [
        str(binary),
        "--model",
        str(paths["model"]),
        "--alias",
        ALIAS,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--ctx-size",
        str(profile.context),
        "--predict",
        str(profile.max_tokens),
        "--parallel",
        "1",
        "--metrics",
        "--no-webui",
        "--jinja",
        "--fit",
        "off",
        "--batch-size",
        "512",
        "--ubatch-size",
        "256",
        "--temp",
        "1.0",
        "--top-p",
        "0.95",
        "--top-k",
        "64",
        "--min-p",
        "0",
        "--chat-template-kwargs",
        json.dumps({"reasoning_effort": profile.reasoning}),
        "--reasoning-budget",
        str(profile.reasoning_budget),
        "--cache-type-k",
        profile.cache_k,
        "--cache-type-v",
        profile.cache_v,
        "--flash-attn",
        "on",
        "--n-gpu-layers",
        "all" if gpu else "0",
    ]
    if gpu:
        args += ["--split-mode", "layer", "--tensor-split", "1,1"]
    if "draft" in paths:
        args += [
            "--spec-draft-model",
            str(paths["draft"]),
            "--spec-type",
            "draft-dflash2",
            "--spec-draft-n-max",
            "15",
            "--spec-draft-ngl",
            "all" if gpu else "0",
        ]
    return args


def server_env(binary):
    libs = [binary.parent, *binary.parent.parent.glob("cudart-*")]
    env = {k: os.environ[k] for k in ("PATH", "HOME", "CUDA_VISIBLE_DEVICES") if k in os.environ}
    env["LD_LIBRARY_PATH"] = os.pathsep.join(
        [*map(str, libs), os.environ.get("LD_LIBRARY_PATH", "")]
    ).rstrip(":")
    return env


def require_t4():
    names = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], text=True, timeout=10
    ).splitlines()
    if len(names) != 2 or not all("T4" in name for name in names):
        raise RuntimeError(f"Select 2 × T4 in Kaggle. Found {names}")


class Server:
    def __init__(self, binary, paths, log, gpu=True, inference=None):
        self.inference = inference
        self.binary, self.paths, self.log, self.gpu = binary, paths, log, gpu
        self.proc = None
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    def start(self, timeout=420):
        if self.proc is not None:
            raise RuntimeError("Already started")
        env = server_env(self.binary)
        with self.log.open("wb") as f:
            self.proc = subprocess.Popen(
                command(self.binary, self.paths, self.port, self.gpu, self.inference),
                env=env,
                stdout=f,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        try:
            until = time.monotonic() + timeout
            while self.proc.poll() is None and time.monotonic() < until:
                try:
                    if json.loads(api(self.port, "health"))["status"] == "ok":
                        data = json.loads(api(self.port, "v1/models"))["data"]
                        if ALIAS not in [row["id"] for row in data]:
                            raise RuntimeError("Unexpected server model")
                        metrics(self.port)
                        return
                except OSError:
                    pass
                time.sleep(0.5)
            raise RuntimeError(
                "llama-server startup failed\n" + self.log.read_text(errors="replace")[-2500:]
            )
        except BaseException:
            self.stop()
            raise

    def stop(self):
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc = None
