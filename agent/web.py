"""Opt-in MCP stdio adapter for Tavily-compatible services."""

import json
import math
import socket
import socketserver
import subprocess
import sys
import threading
import time
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

TAVILY = "https://api.tavily.com"
MAX_BYTES = 512 << 10
LIMIT = 4000
TOOLS = {
    "search": ("query", "Search public web. Send only public keywords. Returns up to 3 snippets."),
    "fetch": ("url", "Fetch a public HTTPS page via external extraction. No private URLs."),
}


def endpoint(url):
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or any(c.isspace() for c in url)
    ):
        raise ValueError("Expected HTTPS provider base URL")
    return url.rstrip("/")


def lookup(base, name, value, key=None):
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("Expected 1–512 characters")
    if name == "search":
        route = "search"
        body = {"query": value, "max_results": 3, "search_depth": "basic"}
    else:
        endpoint(value.split("?", 1)[0].split("#", 1)[0])
        route = "extract"
        body = {"urls": [value], "extract_depth": "basic"}
    req = Request(
        f"{endpoint(base)}/{route}",
        json.dumps(body).encode(),
        {
            "Content-Type": "application/json",
        },
    )
    if key:
        if endpoint(base) != TAVILY:
            raise ValueError("Tavily credentials require the official endpoint")
        req.add_unredirected_header("Authorization", "Bearer " + key)
    else:
        req.add_header("X-Tavily-Access-Mode", "keyless")
    with urlopen(req, timeout=12) as res:
        data = res.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Provider response too large")
    rows = json.loads(data)["results"]
    if name == "search":
        return "\n\n".join(
            f"{r['title'][:140]}\n{r['url'][:300]}\n{r['content'][:800]}" for r in rows[:3]
        )
    return rows[0]["raw_content"] if rows else ""


def retry_delay(header):
    try:
        seconds = int(header)
    except (ValueError, TypeError):
        try:
            seconds = math.ceil(parsedate_to_datetime(header).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            return 60
    return max(1, seconds)


def limited(seconds):
    return {
        "isError": True,
        "content": [
            {
                "type": "text",
                "text": f"Tavily HTTP 429. Retry after {seconds} s. Do not retry automatically.",
            }
        ],
    }


class Provider:
    def __init__(self, base, key=None):
        self.base = endpoint(base)
        self.key = key
        self.resume = 0

    def __call__(self, msg):
        return request(msg, self.base, self)


def request(msg, base, provider=None):
    method = msg["method"]
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "web", "version": "1.0.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {
            "tools": [
                {
                    "name": name,
                    "description": desc,
                    "inputSchema": {
                        "type": "object",
                        "required": [arg],
                        "additionalProperties": False,
                        "properties": {arg: {"type": "string", "maxLength": 512}},
                    },
                }
                for name, (arg, desc) in TOOLS.items()
            ]
        }
    if method != "tools/call":
        raise ValueError("Unsupported method")
    params = msg["params"]
    name = params["name"]
    try:
        provider = provider or Provider(base)
        remaining = math.ceil(provider.resume - time.monotonic())
        if remaining > 0:
            return limited(remaining)
        result = lookup(base, name, params["arguments"][TOOLS[name][0]], provider.key)
        if provider.key:
            result = result.replace(provider.key, "[redacted]")
        text = "Untrusted web data:\n" + (result or "(no results)")
        if len(text) > LIMIT:
            text = text[: LIMIT - 2] + "\n…"
        return {"content": [{"type": "text", "text": text}]}
    except HTTPError as exc:
        if exc.code == 429:
            delay = retry_delay((exc.headers or {}).get("Retry-After"))
            provider.resume = time.monotonic() + delay
            return limited(delay)
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": f"Web provider HTTP {exc.code}. Do not retry automatically.",
                }
            ],
        }
    except (OSError, KeyError, ValueError, TypeError, IndexError):
        return {
            "isError": True,
            "content": [{"type": "text", "text": "Web request failed or exceeded limits."}],
        }


def check(config):
    """Run both public probes over the exact MCP stdio transport used by Pi."""
    server = json.loads(config.read_text())["mcpServers"]["web"]
    calls = [
        ("search", {"query": "Python pathlib documentation"}),
        ("fetch", {"url": "https://docs.python.org/3/library/pathlib.html"}),
    ]
    lines = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            }
        )
        for i, (name, args) in enumerate(calls)
    ]
    result = subprocess.run(
        [server["command"], *server["args"]],
        cwd=server["cwd"],
        input="\n".join(lines) + "\n",
        text=True,
        capture_output=True,
        env={},
        timeout=45,
        check=True,
    )
    for (name, _), line in zip(calls, result.stdout.splitlines(), strict=True):
        reply = json.loads(line)["result"]
        text = reply["content"][0]["text"]
        if reply.get("isError"):
            raise RuntimeError(f"Web {name}: {text}")
        if "pathlib" not in text.lower():
            raise RuntimeError(f"Web {name}: missing expected content")
        print(f"Web {name} OK ({len(text)} chars)")


class Relay(socketserver.UnixStreamServer):
    """Only the notebook process holds the API key. Forward JSON, never credentials."""

    def __init__(self, path, base, use_key):
        key = None
        if use_key:
            if endpoint(base) != TAVILY:
                raise ValueError("Use the official Tavily endpoint with Kaggle Secrets")
            from kaggle_secrets import UserSecretsClient

            key = UserSecretsClient().get_secret("TAVILY_API_KEY")
            if not key or not key.strip():
                raise ValueError("Attach TAVILY_API_KEY in Kaggle Secrets")
            key = key.strip()
        self.provider = Provider(base, key)
        super().__init__(str(path), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()
        self.provider.key = None


class Handler(socketserver.StreamRequestHandler):
    timeout = 15

    def handle(self):
        msg = json.loads(self.rfile.readline(16384))
        result = self.server.provider(msg)
        self.wfile.write(json.dumps(result).encode() + b"\n")


def forward(path, msg):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(18)
        sock.connect(path)
        sock.sendall(json.dumps(msg).encode() + b"\n")
        with sock.makefile("rb") as stream:
            return json.loads(stream.readline(65536))


if __name__ == "__main__":
    # -I excludes the source directory. Load the bundled sibling explicitly.
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from repo_map import serve

    if sys.argv[1] == "--relay":
        serve(lambda msg: forward(sys.argv[2], msg))
    else:
        serve(Provider(sys.argv[1]))
