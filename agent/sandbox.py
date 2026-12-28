"""Pi's shellPath selects isolated Bash, explicit native Bash or no shell."""

import shlex
import subprocess
from pathlib import Path


def shell_path(config, workspace, mode, bash, dependencies=None, node=None):
    if bash not in ("auto", "required", "off", "native"):
        raise ValueError("BASH must be auto, required, off or native")
    if mode == "read_only" or bash == "off":
        return "/bin/false"
    if bash == "native":
        return "/bin/bash"
    args = [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/tmp/home",
        "--setenv",
        "HOME",
        "/tmp/home",
        "--setenv",
        "LANG",
        "C.UTF-8",
    ]
    for name in ("/bin", "/lib", "/lib64", "/sbin", "/opt/conda", "/etc/ld.so.cache"):
        if Path(name).exists():
            args += ["--ro-bind", name, name]
    path = "/opt/conda/bin:/usr/local/bin:/usr/bin:/bin"
    if node and (node / "bin/node").is_file():
        args += ["--ro-bind", str(node), "/tools/node"]
        path = "/tools/node/bin:" + path
    if dependencies:
        deps = Path(dependencies).resolve(strict=True)
        if (
            not deps.is_dir()
            or deps in config.parents
            or deps.is_relative_to(config.parent)
            or any(deps.is_relative_to(d) for d in ("/proc", "/dev", "/sys", "/run", "/etc"))
        ):
            raise ValueError("Use a separate, trusted dependency directory without secrets")
        args += [
            "--ro-bind",
            str(deps),
            "/deps",
            "--setenv",
            "PYTHONPATH",
            "/deps",
            "--setenv",
            "NODE_PATH",
            "/deps/node_modules",
        ]
        path = "/deps/bin:/deps/node_modules/.bin:" + path
    if not any(Path(d, "python").is_file() for d in path.split(":")):
        args += ["--symlink", "/usr/bin/python3", "/tools/python"]
        path += ":/tools"
    args += [
        "--setenv",
        "PATH",
        path,
        "--bind",
        str(workspace),
        "/workspace",
        "--chdir",
        "/workspace",
        "/bin/bash",
        "--noprofile",
        "--norc",
    ]
    script = config / "bash"
    script.write_text("#!/bin/sh\nexec " + shlex.join(args) + ' "$@"\n')
    script.chmod(0o700)
    try:
        subprocess.run(
            [script, "-c", '[[ -n "$BASH_VERSION" && $PWD == /workspace && -w . && -z "$PROBE" ]]'],
            env={"PROBE": "hidden"},
            cwd=workspace,
            capture_output=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        reason = (getattr(exc, "stderr", None) or b"").decode(errors="replace")[:200]
        message = f"Bash disabled: bubblewrap with user namespaces required. {reason or type(exc).__name__}"
        if bash == "required":
            raise RuntimeError(message) from exc
        print(message)
        return "/bin/false"
    return str(script)
