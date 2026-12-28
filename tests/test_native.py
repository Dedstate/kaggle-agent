import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from agent import web
from agent.inference import Inference
from agent.pi import configure
from agent.server import command
from agent.state import restore, snapshot
from agent.stores import ROOT


class Native(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.config = self.state / "agent"

    def test_native_rejects_secrets(self):
        from agent.launcher import launch

        for opts in ({"state_dataset": "user/my-state"}, {"tavily_key": True}):
            with self.subTest(opts=opts), self.assertRaisesRegex(ValueError, "native"):
                launch("chat", "test", output=self.state, bash="native", **opts)

    def test_native_read_only(self):
        _, _, env = configure(ROOT, self.state, 1, mode="read_only", bash="native")
        self.assertNotIn("bash", env["KA_TOOLS"])
        self.assertEqual(env["KA_BASH"], "disabled")

    def test_isolation_failure(self):
        with patch("agent.sandbox.subprocess.run", side_effect=PermissionError):
            _, _, env = configure(ROOT, self.state, 1)
            self.assertNotIn("bash", env["KA_TOOLS"])
            settings = json.loads((self.config / "settings.json").read_text())
            self.assertEqual(settings["shellPath"], "/bin/false")
            with self.assertRaisesRegex(RuntimeError, "bubblewrap"):
                configure(ROOT, self.state, 1, bash="required")

    def test_native_boundaries(self):
        _, workspace, env = configure(ROOT, self.state, 1)
        if "bash" not in env["KA_TOOLS"].split(","):
            self.skipTest("bubblewrap user namespaces unavailable")
        shell = json.loads((self.config / "settings.json").read_text())["shellPath"]
        code = """
set -eu
test -n "$BASH_VERSION"
test -z "${TAVILY_API_KEY:-}"
test ! -e "$1"
test ! -e /kaggle/input
test ! -w /usr/bin
python3 -c 'import socket; assert not [n for i,n in socket.if_nameindex() if n!="lo"]'
printf '%s' "$BASH_VERSION" > native.txt
"""
        subprocess.run(
            [shell, "-c", code, "test", str(self.config / "settings.json")],
            cwd=workspace,
            env={**env, "TAVILY_API_KEY": "sentinel"},
            timeout=10,
            check=True,
        )
        self.assertTrue((workspace / "native.txt").read_text().startswith("5."))

    def test_dependency_links_not_archived(self):
        workspace = self.state / "workspace"
        venv = workspace / ".venv/bin"
        venv.mkdir(parents=True)
        (venv / "python").symlink_to(sys.executable)
        (workspace / "answer.py").write_text("print(42)")
        restored = self.state / "restored"
        restore(snapshot(self.state, self.state / "exports"), restored)
        self.assertFalse((restored / "workspace/.venv").exists())
        self.assertEqual((restored / "workspace/answer.py").read_text(), "print(42)")

    def test_shared_profile(self):
        profile = {
            "context": 32768,
            "reasoning": "medium",
            "reasoning_budget": 512,
            "max_tokens": 6144,
            "eval_tokens": 768,
            "cache_k": "q8_0",
            "cache_v": "f16",
        }
        _, _, env = configure(ROOT, self.state, 1, inference=profile, bash="off")
        settings = json.loads((self.config / "settings.json").read_text())
        model = json.loads((self.config / "models.json").read_text())["providers"]["kaggle-local"][
            "models"
        ][0]
        self.assertEqual(model["contextWindow"], 32768)
        self.assertEqual(model["maxTokens"], 6144)
        self.assertEqual(env["KA_CONTEXT"], "32768")
        self.assertEqual(
            settings["compaction"],
            {"enabled": True, "reserveTokens": 10240, "keepRecentTokens": 4096},
        )
        cmd = command("server", {"model": "a"}, 1, inference=profile)
        for flag, value in {
            "--ctx-size": "32768",
            "--predict": "6144",
            "--cache-type-k": "q8_0",
            "--cache-type-v": "f16",
            "--reasoning-budget": "512",
        }.items():
            self.assertEqual(cmd[cmd.index(flag) + 1], value)
        self.assertEqual(
            json.loads(cmd[cmd.index("--chat-template-kwargs") + 1]), {"reasoning_effort": "medium"}
        )

    def test_reject_bad_profiles(self):
        for kwargs in (
            {"context": 8192},
            {"max_tokens": True},
            {"reasoning_budget": 384},
            {"context": 8192, "max_tokens": 4096},
            {"cache_k": "invalid"},
            {"reasoning": "none"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Inference(**kwargs)

    def test_secret_relay_over_stdio(self):
        secret = "sentinel-private"
        client = Mock()
        client.UserSecretsClient.return_value.get_secret.return_value = secret
        with patch.dict(sys.modules, {"kaggle_secrets": client}):
            relay = web.Relay(self.state / "test.sock", web.TAVILY, True)
        self.addCleanup(relay.close)
        client.UserSecretsClient.return_value.get_secret.assert_called_once_with("TAVILY_API_KEY")
        args, _, env = configure(
            ROOT, self.state, 1, web=web.TAVILY, web_socket=relay.server_address, bash="off"
        )
        config = self.config / "mcp.json"
        self.assertNotIn(secret, str((args, env, config.read_text())))

        def send(req, timeout):
            self.assertEqual(req.get_header("Authorization"), "Bearer " + secret)
            self.assertNotIn("Authorization", req.headers)
            self.assertNotIn("keyless", str(req.headers))
            return io.BytesIO(
                json.dumps(
                    {
                        "results": [
                            {
                                "title": "pathlib",
                                "url": "https://docs.python.org",
                                "content": secret,
                                "raw_content": "pathlib " + secret,
                            }
                        ]
                    }
                ).encode()
            )

        with patch.object(web, "urlopen", side_effect=send) as http:
            web.check(config)
            self.assertEqual(http.call_count, 2)
            result = web.forward(
                relay.server_address,
                {
                    "method": "tools/call",
                    "params": {"name": "search", "arguments": {"query": "pathlib"}},
                },
            )
            self.assertNotIn(secret, str(result))
            self.assertIn("[redacted]", str(result))
        with self.assertRaises(ValueError):
            web.lookup("https://example.org", "search", "query", secret)

    def test_keyless_relay_rate_limit(self):
        relay = web.Relay(self.state / "test.sock", web.TAVILY, False)
        self.addCleanup(relay.close)
        configure(ROOT, self.state, 1, web=web.TAVILY, web_socket=relay.server_address, bash="off")
        error = HTTPError(web.TAVILY, 429, "rate limited", {"Retry-After": "600"}, None)
        with patch.object(web, "urlopen", side_effect=error) as send:
            with self.assertRaisesRegex(RuntimeError, "HTTP 429.*600"):
                web.check(self.config / "mcp.json")
            send.assert_called_once()
            self.assertIn("keyless", str(send.call_args.args[0].headers))

    def test_rate_limit(self):
        provider = web.Provider(web.TAVILY)
        error = HTTPError(web.TAVILY, 429, "rate limited", {"Retry-After": "600"}, None)
        msg = {"method": "tools/call", "params": {"name": "search", "arguments": {"query": "q"}}}
        with patch.object(web, "urlopen", side_effect=error) as send:
            for _ in range(2):
                reply = provider(msg)
                self.assertTrue(reply["isError"])
                self.assertIn("600", str(reply))
            send.assert_called_once()
            self.assertIn("keyless", str(send.call_args.args[0].headers))
        self.assertEqual(web.retry_delay(None), 60)
        with patch.object(web.time, "time", return_value=0):
            self.assertEqual(web.retry_delay("Thu, 01 Jan 1970 00:01:30 GMT"), 90)
