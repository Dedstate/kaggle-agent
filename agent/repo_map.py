"""Single-tool, read-only MCP stdio server. No source body or prompt injection."""

import ast
import json
import os
import sys
from pathlib import Path


def repo_map(root, limit=120):
    rows = []
    visited = 0
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".")
            and d not in {"node_modules", "__pycache__", "dist", "build", "venv"}
        )
        visited += 1
        if visited > 500:
            rows.append("… directory limit")
            break
        for name in sorted(names):
            p = Path(base, name)
            if (
                name.startswith(".")
                or p.suffix
                not in {
                    ".py",
                    ".md",
                    ".ipynb",
                    ".ts",
                    ".js",
                    ".mjs",
                    ".rs",
                    ".go",
                    ".c",
                    ".cpp",
                    ".h",
                    ".java",
                    ".toml",
                }
                or p.is_symlink()
                or not p.is_file()
            ):
                continue
            row = str(p.relative_to(root))
            if p.suffix == ".py" and p.stat().st_size <= 128 * 1024:
                try:
                    body = ast.parse(p.read_bytes()).body
                    row += " " + " ".join(
                        f"{n.name}:{n.lineno}"
                        for n in body
                        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                    )
                except (SyntaxError, ValueError, RecursionError):
                    row += " [parse error]"
            rows.append(row[:220])
            if len(rows) >= limit:
                return "\n".join(rows + ["… file limit"])[:8000]
    return "\n".join(rows)[:8000] or "(empty workspace)"


def request(msg):
    method = msg["method"]
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "repo", "version": "1.0.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {
            "tools": [
                {
                    "name": "map",
                    "description": "Workspace files and Python symbols with line numbers",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                }
            ]
        }
    if method == "tools/call" and msg["params"]["name"] == "map":
        return {"content": [{"type": "text", "text": repo_map(Path.cwd())}]}
    raise ValueError("Unsupported method or tool")


def serve(request):
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        try:
            reply["result"] = request(msg)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            reply["error"] = {"code": -32603, "message": str(exc)}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve(request)
