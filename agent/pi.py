"""Generate disposable Pi settings. The only configured provider is loopback."""

import json
import os
import subprocess
import sys

from .inference import Inference
from .sandbox import shell_path
from .stores import ROOT, node_bin, write_json

ALIAS = "muse-glimmer"
MEMORY = ["memory_add", "memory_remove", "memory_replace", "memory_search", "session_search"]


def configure(
    runtime,
    state,
    port,
    mode="coding",
    shake=False,
    memory=True,
    mcp=True,
    web=None,
    bash="auto",
    dependencies=None,
    inference=None,
    web_socket=None,
):
    profile = Inference(**(inference or {}))
    if mode not in ("coding", "read_only"):
        raise ValueError(mode)
    state = state.resolve()
    config, workspace, sessions = state / "agent", state / "workspace", state / "sessions"
    for p in (workspace, sessions, config, state / "home", state / "audit"):
        p.mkdir(parents=True, exist_ok=True)
    shell = shell_path(
        config, workspace, mode, bash, dependencies, node_bin(runtime.resolve()).parent
    )
    modules = runtime.resolve() / "node_modules"
    path = os.pathsep.join(
        map(
            str,
            [
                node_bin(runtime.resolve()),
                modules / "@gjuoun/fd-linux-x64/bin",
                modules / "@vscode/ripgrep-linux-x64/bin",
                os.environ["PATH"],
            ],
        )
    )
    env = {
        "PATH": path,
        "HOME": str(state / "home"),
        "LANG": "C.UTF-8",
        "PI_CODING_AGENT_DIR": str(config),
        "PI_OFFLINE": "1",
        "PI_SKIP_VERSION_CHECK": "1",
        "KA_MODE": mode,
        "KA_BASH": {"/bin/bash": "native", "/bin/false": "disabled"}.get(shell, "isolated"),
        "KA_CONTEXT": str(profile.context),
        "KA_LIMIT": str(profile.max_tokens),
        "KA_PYTHON": sys.executable,
        "KA_VERIFY": str(ROOT / "agent/verify.py"),
        "KA_SKILLS": str(ROOT / "skills"),
        "KA_AUDIT": str(state / "audit/events.jsonl"),
    }
    provider = {
        "baseUrl": f"http://127.0.0.1:{port}/v1",
        "api": "openai-completions",
        "apiKey": "local",
        "models": [
            {"id": ALIAS, "contextWindow": profile.context, "maxTokens": profile.max_tokens}
        ],
    }
    write_json(config / "models.json", {"providers": {"kaggle-local": provider}})
    write_json(
        config / "settings.json",
        {
            "shellPath": shell,
            "defaultProvider": "kaggle-local",
            "defaultModel": ALIAS,
            "defaultProjectTrust": "never",
            "cacheWarming": "off",
            "enableInstallTelemetry": False,
            "retry": {"enabled": False},
            "compaction": profile.compaction(),
        },
    )
    write_json(
        config / "hermes-memory-config.json",
        {
            "memoryMode": "policy-only",
            "reviewEnabled": False,
            "flushOnCompact": False,
            "flushOnShutdown": False,
            "autoConsolidate": False,
            "memoryOverflowStrategy": "reject",
            "correctionDetection": False,
            "skillsEnabled": False,
            "standingInstructionsEnabled": False,
            "failureInjectionEnabled": False,
        },
    )
    write_json(config / "pi-shake.json", {"auto": False})
    repo = {
        "command": sys.executable,
        "args": ["-I", str(ROOT / "agent/repo_map.py")],
        "cwd": str(workspace),
        "exposure": "direct",
    }
    servers = {"repo": repo} if mcp else {}
    if web:
        from .web import endpoint

        target = ["--relay", web_socket] if web_socket else [endpoint(web)]
        servers["web"] = {**repo, "args": ["-I", str(ROOT / "agent/web.py"), *target]}
    write_json(config / "mcp.json", {"mcpServers": servers})
    tools = ["read", "ls", "find", "grep"] + (["edit", "write"] if mode == "coding" else [])
    if shell != "/bin/false":
        tools.append("bash")
    args = [
        str(modules / ".bin/pi"),
        "--provider",
        "kaggle-local",
        "--model",
        ALIAS,
        "--offline",
        "--no-approve",
        "--no-extensions",
        "--no-context-files",
        "--no-prompt-templates",
        "--no-skills",
        "--skill",
        str(ROOT / "skills"),
        "--session-dir",
        str(sessions),
        "-e",
        str(ROOT / "agent/guard.ts"),
        "-e",
        str(ROOT / "agent/oppi.ts"),
    ]
    if memory:
        args += ["-e", str(modules / "pi-hermes-memory/src/index.ts")]
        tools += MEMORY if mode == "coding" else ["memory_search", "session_search"]
    if shake:
        args += ["-e", str(modules / "@chandra447/pi-shake/src/index.ts")]
    if servers:
        args += ["-e", "builtin:mcp"]
    else:
        args += ["--no-mcp"]
    if mcp:
        tools += ["mcp__repo__map"]
    if web:
        tools += ["mcp__web__search", "mcp__web__fetch"]
    env["KA_TOOLS"] = ",".join(tools)
    args += ["--tools", env["KA_TOOLS"]]
    return args, workspace, env


def preflight(args, cwd, env):
    version = subprocess.check_output(
        [args[0], "--version"], env=env, cwd=cwd, text=True, timeout=30
    )
    if version.strip() != "1.12.0":
        raise RuntimeError(version)
    probe = 'new (require("node:sqlite").DatabaseSync)(":memory:").exec("CREATE VIRTUAL TABLE t USING fts5(body)")'
    subprocess.run(["node", "--no-warnings", "-e", probe], env=env, cwd=cwd, check=True, timeout=15)
    for tool in ("fd", "rg"):
        subprocess.run(
            [tool, "--version"], env=env, cwd=cwd, check=True, stdout=subprocess.DEVNULL, timeout=10
        )
    # RPC loads the exact extension set and exits at EOF. Never sends a prompt.
    p = subprocess.run(
        args + ["--mode", "rpc", "--no-session"],
        env=env,
        cwd=cwd,
        input='{"type":"get_commands"}\n',
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    records = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    commands = {
        c["name"]
        for r in records
        if r.get("command") == "get_commands" and r.get("success")
        for c in r["data"]["commands"]
    }
    expected = {"editor"}
    if "memory_search" in env["KA_TOOLS"]:
        expected.add("memory-maintenance")
    if any("pi-shake/src" in a for a in args):
        expected.add("shake")
    if not expected <= commands or not {"guard", "oppi"} <= {r.get("statusKey") for r in records}:
        raise RuntimeError(f"Pi extensions missing: {expected - commands}. {p.stderr[-1000:]}")
