"""Opt-in real INT4 CPU smoke for machines with 32 GiB RAM and the prepared stores."""

import argparse
import json
import tempfile
from pathlib import Path

from .inference import Inference
from .pi import ALIAS, configure, preflight
from .server import Server, api, metrics
from .stores import models, unpack_runtime


def smoke(inputs, runtime, log, inference=None):
    profile = Inference(**(inference or {}))
    paths = models(inputs)
    binary = runtime / "llama-b13735/llama-server"
    if not runtime.exists():
        binary = unpack_runtime(inputs, runtime)
    with tempfile.TemporaryDirectory() as tmp:
        server = Server(binary, paths, log, gpu=False, inference=inference)
        preflight(*configure(runtime, Path(tmp), server.port, shake=True, inference=inference))
        try:
            server.start(timeout=600)
            print("Loaded official target and draft on CPU", flush=True)
            body = {
                "model": ALIAS,
                "temperature": 0,
                "max_tokens": profile.eval_tokens,
                "seed": 42,
                "messages": [
                    {"role": "user", "content": "Return only the integer result of 317 + 29."}
                ],
            }
            data = json.loads(api(server.port, "v1/chat/completions", body, timeout=900))
            counts = metrics(server.port)
            answer = data["choices"][0]["message"].get("content") or ""
            print(
                json.dumps(
                    {
                        "answer": answer,
                        "usage": data["usage"],
                        "timings": data["timings"],
                        "speculation": counts,
                    },
                    ensure_ascii=False,
                )
            )
            if not counts.get("draft_tokens_total") or not counts.get("accepted_tokens_total"):
                raise RuntimeError("No verified draft acceptance")
            if answer.strip().rstrip(".") != "346":
                raise RuntimeError("Unexpected arithmetic answer")
        finally:
            server.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="directory containing Model and Runtime stores")
    parser.add_argument(
        "runtime", type=Path, help="new directory or trusted local unpacked runtime"
    )
    parser.add_argument("--log", type=Path, default=Path("llama-cpu.log"))
    parser.add_argument("--inference", type=json.loads, help="Launcher INFERENCE as JSON")
    args = parser.parse_args()
    smoke(args.inputs, args.runtime.resolve(), args.log, args.inference)
