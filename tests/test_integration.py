"""Real Oppi and Pi with a scripted local OpenAI endpoint."""

import json
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent.pi import configure, preflight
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
                "reasoning_content": f"plan step {index}",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": tool, "arguments": json.dumps(args)},
                    }
                ],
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

    def test_tool_loop_and_session(self):
        self.server.requests = []
        self.server.script = [
            ("write", {"file_path": "hello", "content": "first"}),
            ("edit", {"path": "hello", "edits": [{"old_string": "first", "new_string": "second"}]}),
            ("read", {"path": "hello"}),
            ("bash", {"cmd": "cat hello"}),
        ]
        args, cwd, env = configure(ROOT, self.state, self.server.server_port)
        preflight(args, cwd, env)
        self.assertFalse(self.server.requests)

        def ask(*extra):
            proc = subprocess.run(
                args + list(extra) + ["-p", "Check workspace."],
                cwd=cwd,
                env=env,
                text=True,
                capture_output=True,
                timeout=60,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertIn("DONE", proc.stdout)
            return proc.stdout

        events = [json.loads(line)["type"] for line in ask("--mode", "json").splitlines()]
        self.assertEqual(events.count("tool_execution_start"), 4)
        self.assertEqual(events.count("tool_execution_end"), 4)
        self.assertNotIn("tool_execution_update", events)
        requests = self.server.requests
        self.assertEqual(len(requests), 5)
        first = requests[0]
        self.assertEqual(first["reasoning_effort"], "high")
        self.assertEqual(first["messages"][0]["role"], "system")
        self.assertTrue(first["messages"][0]["content"].startswith("You are oppi,"))
        self.assertCountEqual(
            [t["function"]["name"] for t in first["tools"]], ["bash", "read", "edit", "write"]
        )
        self.assertIn("Wrote hello", str(requests[1]["messages"][-1]))
        self.assertIn("Changed lines", str(requests[2]["messages"][-1]))
        for req in requests[3:]:
            self.assertIn("second", str(req["messages"][-1]))
        self.assertEqual((cwd / "hello").read_text(), "second")
        ask("--continue")
        self.assertEqual(len(requests), 6)
        self.assertTrue(
            any(m.get("reasoning_content") == "plan step 0" for m in requests[-1]["messages"])
        )
        self.assertEqual(len(list((self.state / "sessions").glob("*.jsonl"))), 1)
