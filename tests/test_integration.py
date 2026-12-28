"""Real pinned Pi, Hermes, MCP and Guard. Only the OpenAI transport is scripted."""

import json
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent.eval import agent_case
from agent.pi import configure, preflight
from agent.state import restore, snapshot
from agent.stores import ROOT


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        index = len(self.server.requests) - 1
        if index < len(self.server.script):
            tool, args = self.server.script[index]
            delta = {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": tool, "arguments": json.dumps(args)},
                    }
                ]
            }
            finish = "tool_calls"
        else:
            delta, finish = {"content": getattr(self.server, "answer", "DONE")}, "stop"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for d, stop in [({"role": "assistant"}, None), (delta, None), ({}, finish)]:
            obj = {
                "id": "completion",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "muse-glimmer",
                "choices": [{"index": 0, "delta": d, "finish_reason": stop}],
            }
            if stop and index == 1 and getattr(self.server, "high_usage", False):
                obj["usage"] = {
                    "prompt_tokens": 13000,
                    "completion_tokens": 20,
                    "total_tokens": 13020,
                }
            self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
            if "content" in d and hasattr(self.server, "pause"):
                self.wfile.flush()
                if self.server.pause.wait(12):
                    return
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless((ROOT / "node_modules/.bin/pi").exists(), "run npm ci for Pi integration")
class Integration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run_pi(self, calls, **options):
        self.server.requests = []
        self.server.script = calls
        args, cwd, env = configure(ROOT, self.state, self.server.server_port, **options)
        preflight(args, cwd, env)
        proc = subprocess.run(
            args + ["-p", "Check workspace."],
            check=False,
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("DONE", proc.stdout)
        requests = self.server.requests
        self.assertEqual(len(requests), len(calls) + 1, proc.stderr)
        self.tools = {t["function"]["name"] for t in requests[0]["tools"]}
        self.assertEqual("bash" in self.tools, "bash" in env["KA_TOOLS"].split(","))
        self.assertEqual(
            requests[0]["max_completion_tokens"],
            options.get("inference", {}).get("max_tokens", 2048),
        )
        self.assertIn("Oppi", str(requests[0]["messages"]))
        self.assertIn("skills/notebook", str(requests[0]["messages"]))
        return [r["messages"][-1]["content"] for r in requests[1:]]

    def test_explicit_native_bash(self):
        results = self.run_pi(
            [
                ("bash", {"command": "uname -s > native.txt"}),
                ("bash", {"command": "cat native.txt"}),
            ],
            bash="native",
        )
        self.assertIn("Linux", str(results[1]))
        self.assertEqual((self.state / "workspace/native.txt").read_text(), "Linux\n")
        settings = json.loads((self.state / "agent/settings.json").read_text())
        self.assertEqual(settings["shellPath"], "/bin/bash")

    def test_custom_limit(self):
        self.run_pi([], bash="off", inference={"context": 32768, "max_tokens": 1024})
        self.assertNotIn("bash", self.tools)

    def test_auto_compaction(self):
        self.server.requests = []
        self.server.script = [("read", {"path": "history.txt"})]
        self.server.high_usage = True
        args, cwd, env = configure(ROOT, self.state, self.server.server_port, shake=True)
        (cwd / "history.txt").write_text("long tool history. " * 1300)
        subprocess.run(
            args + ["-p", "Read history.txt."],
            env=env,
            cwd=cwd,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )
        rows = [
            json.loads(line)
            for path in (self.state / "sessions").glob("*.jsonl")
            for line in path.read_text().splitlines()
        ]
        self.assertTrue(
            any(r["type"] == "compaction" for r in rows),
            ([r["type"] for r in rows], len(self.server.requests)),
        )
        self.assertGreater(len(self.server.requests), 2)

    def test_web_tools(self):
        result = self.run_pi(
            [("mcp__web__fetch", {"url": "file:///invalid"})], web="https://api.tavily.com"
        )
        self.assertIn("mcp__web__search", self.tools)
        self.assertIn("Web request failed", str(result))

    def test_shell_search(self):
        _, _, env = configure(ROOT, self.state, self.server.server_port)
        if "bash" not in env["KA_TOOLS"].split(","):
            self.skipTest("bubblewrap user namespaces unavailable")
        deps = self.state.parent / (self.state.name + "-deps")
        deps.mkdir()
        self.addCleanup(shutil.rmtree, deps)
        (deps / "answerlib.py").write_text("value = 42")
        results = self.run_pi(
            [
                ("write", {"file_path": "answer.py", "content": "print(6 * 7)"}),
                ("ls", {}),
                ("find", {"pattern": "*.py"}),
                ("grep", {"pattern": "print"}),
                ("bash", {"command": "python answer.py && echo persist > scratch"}),
                (
                    "bash",
                    {
                        "command": "cat scratch; python -c 'import answerlib; print(answerlib.value)'; cat ../agent/models.json || echo isolated"
                    },
                ),
                ("grep", {"pattern": "local", "path": "../agent"}),
            ],
            shake=True,
            bash="required",
            dependencies=deps,
        )
        for result in results[1:4]:
            self.assertIn("answer.py", str(result))
        self.assertIn("42", str(results[4]))
        self.assertEqual((self.state / "workspace/scratch").read_text(), "persist\n")
        self.assertIn("42", str(results[5]))
        self.assertIn("persist", str(results[5]))
        self.assertIn("isolated", str(results[5]))
        self.assertIn("Guard:", str(results[6]))

    def test_manual_shake(self):
        workspace = self.state / "workspace"
        workspace.mkdir()
        original = "text to recover\n" * 900
        (workspace / "blob.txt").write_text(original)
        (workspace / "recent.txt").write_text("new data to keep\n" * 1150)
        self.run_pi(
            [("read", {"path": "blob.txt"}), ("read", {"path": "recent.txt"})],
            shake=True,
            memory=False,
        )
        args, cwd, env = configure(
            ROOT, self.state, self.server.server_port, shake=True, memory=False
        )
        subprocess.run(
            args + ["--continue", "-p", "/shake"],
            cwd=cwd,
            env=env,
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        self.assertEqual(len(self.server.requests), 3)
        copies = list((self.state / "agent/pi-shake").rglob("*.txt"))
        self.assertEqual(len(copies), 1)
        self.assertIn(original.strip(), copies[0].read_text())
        recovered = self.run_pi(
            [("read", {"path": str(copies[0]), "limit": 8})], shake=True, memory=False
        )
        self.assertIn("text to recover", str(recovered[0]))

    def test_pipeline(self):
        results = self.run_pi(
            [
                ("write", {"path": "../outside.py", "content": "invalid"}),
                ("write", {"path": "foo.py", "content": "def broken(:\n"}),
                ("write", {"path": "foo.py", "content": "def answer(): return 42\n"}),
                ("mcp__repo__map", {}),
                ("memory_add", {"target": "memory", "content": "Use indigo panels for charts."}),
                ("memory_search", {"query": "indigo"}),
            ],
            shake=True,
        )
        self.assertFalse((self.state / "outside.py").exists())
        self.assertIn("Guard:", str(results[0]))
        self.assertIn("SyntaxError", str(results[1]))
        self.assertIn("Python compilation passed", str(results[2]))
        self.assertIn("answer:1", str(results[3]))
        self.assertIn("indigo", str(results[5]), str(results[4:]))
        self.assertTrue(any("indigo" in p.read_text() for p in self.state.rglob("*.md")))
        self.assertTrue(
            any(
                sqlite3.connect(p)
                .execute("select count(*) from sqlite_master where sql like '%fts5%'")
                .fetchone()[0]
                for p in self.state.rglob("*.db")
            )
        )

        archive = snapshot(self.state, self.state / "exports")
        self.state = self.state / "restored"
        restore(archive, self.state)
        restored = self.run_pi([("memory_search", {"query": "indigo"})], mode="read_only")
        self.assertIn("indigo", str(restored))
        self.assertNotIn("memory_add", self.tools)
        self.assertNotIn("write", self.tools)

    def test_guard_and_edit(self):
        workspace = self.state / "workspace"
        workspace.mkdir()
        (workspace / "linked").symlink_to(self.state)
        (workspace / "example.py").write_text("x = 1")
        results = self.run_pi(
            [
                ("read", {"path": "linked/config.json"}),
                ("write", {"path": ".pi/settings.json", "content": "{}"}),
                (
                    "edit",
                    {"path": "example.py", "edits": [{"oldText": "x = 1", "newText": "x = 2"}]},
                ),
                ("read", {"path": "example.py"}),
            ],
            memory=False,
        )
        self.assertIn("Guard:", str(results[0]))
        self.assertIn("Guard:", str(results[1]))
        self.assertIn("Python compilation passed", str(results[2]))
        self.assertIn("x = 2", str(results[3]))
        audit = [
            json.loads(line)
            for line in (self.state / "audit/events.jsonl").read_text().splitlines()
        ]
        self.assertEqual(sum(r["status"] == "blocked" for r in audit), 2)
        self.assertTrue(any(r["status"] == "verified" and r["id"] for r in audit))

    def test_eval_isolated(self):
        self.server.requests = []
        self.server.script = [
            ("read", {"path": "calc.py"}),
            ("edit", {"path": "calc.py", "edits": [{"oldText": "a - b", "newText": "a + b"}]}),
        ]
        result = agent_case(ROOT, self.server.server_port, {"memory": False}, "pi_edit")
        self.assertTrue(result["passed"], result)
        self.assertEqual(len(self.server.requests), 3)
        self.assertTrue(
            all(r["temperature"] == 0 and r["seed"] == 42 for r in self.server.requests)
        )

    def test_read_only(self):
        self.run_pi([], mode="read_only", memory=False, mcp=False)
        self.assertEqual(self.tools, {"read", "ls", "find", "grep"})
