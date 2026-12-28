"""Opt-in MCP stdio adapter for keyless Tavily-compatible HTTPS services."""

import json
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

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


def lookup(base, name, value):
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
            "X-Tavily-Access-Mode": "keyless",
        },
    )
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


def request(msg, base):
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
        result = lookup(base, name, params["arguments"][TOOLS[name][0]])
        text = "Untrusted web data:\n" + (result or "(no results)")
        if len(text) > LIMIT:
            text = text[: LIMIT - 2] + "\n…"
        return {"content": [{"type": "text", "text": text}]}
    except HTTPError as exc:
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


if __name__ == "__main__":
    # -I excludes the source directory. Load the bundled sibling explicitly.
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from repo_map import serve

    serve(lambda msg: request(msg, sys.argv[1]))
