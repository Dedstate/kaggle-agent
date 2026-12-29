"""Point stock Pi at the local Muse server and load upstream Oppi."""

import json
import os
import subprocess
from pathlib import Path

from .inference import ALIAS, CONTEXT, MAX_TOKENS, REASONING
from .stores import ROOT, node_bin, write_json

RPC_TIMEOUT = 60
OPPI = ROOT / "vendor/oppi/extension/oppi.ts"
PI_VERSION = json.loads((ROOT / "package.json").read_text())["dependencies"][
    "@earendil-works/pi-coding-agent"
]


def _write_provider(config: Path, port: int) -> None:
    provider = {
        "baseUrl": f"http://127.0.0.1:{port}/v1",
        "api": "openai-completions",
        "apiKey": "local",
        "models": [
            {
                "id": ALIAS,
                "contextWindow": CONTEXT,
                "maxTokens": MAX_TOKENS,
                "reasoning": True,
                "compat": {"supportsDeveloperRole": False, "supportsStore": False},
            }
        ],
    }
    write_json(config / "models.json", {"providers": {"kaggle-local": provider}})


def configure(runtime: Path, state: Path, port: int) -> tuple[list[str], Path, dict[str, str]]:
    runtime = runtime.resolve()
    state = state.resolve()
    config, workspace, sessions = state / "agent", state / "workspace", state / "sessions"
    for path in (workspace, sessions, config, state / "home"):
        path.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": f"{node_bin(runtime)}:{os.environ['PATH']}",
        "HOME": str(state / "home"),
        "LANG": "C.UTF-8",
        "PI_CODING_AGENT_DIR": str(config),
        "PI_OFFLINE": "1",
        "PI_TELEMETRY": "0",
    }
    _write_provider(config, port)
    args = [
        str(runtime / "node_modules/.bin/pi"),
        "--provider",
        "kaggle-local",
        "--model",
        ALIAS,
        "--thinking",
        REASONING,
        "--session-dir",
        str(sessions),
        "--offline",
        "--no-approve",
        "--no-extensions",
        "--no-mcp",
        "--extension",
        str(OPPI),
    ]
    return args, workspace, env


def preflight(args: list[str], cwd: Path, env: dict[str, str]) -> None:
    # Verify the installed CLI and its version without starting a second Node process.
    cli = Path(args[0])
    package = cli.parents[1] / "@earendil-works/pi-coding-agent"
    metadata = json.loads((package / "package.json").read_text())
    if cli.resolve() != (package / metadata["bin"]["pi"]).resolve():
        raise RuntimeError("Unexpected Pi executable")
    version = metadata["version"]
    if version != PI_VERSION:
        raise RuntimeError(f"Expected Pi {PI_VERSION}, found {version}")
    # Ask Pi for its resolved configuration without invoking the model.
    proc = subprocess.run(
        args + ["--mode", "rpc", "--no-session"],
        env=env,
        cwd=cwd,
        input='{"type":"get_state"}\n',
        capture_output=True,
        text=True,
        timeout=RPC_TIMEOUT,
        check=False,
    )
    records = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    state = next(
        (r["data"] for r in records if r.get("command") == "get_state" and r.get("success")), {}
    )
    model = state.get("model") or {}
    if (
        proc.returncode != 0
        or model.get("id") != ALIAS
        or model.get("contextWindow") != CONTEXT
        or state.get("thinkingLevel") != REASONING
        or not state.get("autoCompactionEnabled")
        or any(r.get("type") == "extension_error" for r in records)
        or "Failed to load" in proc.stderr
    ):
        raise RuntimeError(f"Pi startup failed: {proc.stderr[-1000:]} {proc.stdout[-1500:]}")
