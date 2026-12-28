import ast
import base64
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from agent import eval as mini_eval
from agent import gguf, server, state, stores
from agent.launcher import Session
from agent.repo_map import repo_map
from agent.verify import verify
from scripts.release import build


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class State(Temp):
    def test_roundtrip(self):
        src = self.root / "source"
        for prefix in state.PREFIXES:
            path = src / prefix / "data"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(prefix)
        for name in ("agent/auth.json", "agent/mcp.json", "workspace/.env", "workspace/a.key"):
            (src / name).write_text("private")
        file = state.snapshot(src, self.root / "exports")
        dest = self.root / "restored"
        state.restore(file, dest)
        self.assertEqual(
            sorted(p.read_text() for p in dest.rglob("*") if p.is_file()), sorted(state.PREFIXES)
        )
        with self.assertRaises(FileExistsError):
            state.restore(file, dest)

    def test_reject_unsafe_and_corrupt_archives_atomically(self):
        for name in (
            "workspace/../oops",
            "/tmp/x",
            "agent/settings.json",
            "sessions/.hidden",
            "workspace/ok",
        ):
            with self.subTest(name=name):
                path = self.root / "state.zip"
                good = hashlib.sha256(b"value").hexdigest()
                files = {"sessions/foo": good, name: good if name != "workspace/ok" else "0" * 64}
                with zipfile.ZipFile(path, "w") as z:
                    z.writestr(
                        "manifest.json", json.dumps({"format": "ka-state-2", "files": files})
                    )
                    for key in files:
                        z.writestr(key, b"value")
                with self.assertRaises(ValueError):
                    state.restore(path, self.root / "out")
                self.assertFalse((self.root / "out").exists())

    def test_project_map(self):
        project = self.root / "source"
        project.mkdir()
        (project / "secret.pem").write_text("private")
        (project / ".env").write_text("private")
        (project / "test.py").write_text("class A: pass\nasync def b(): pass")
        (project / "linked.py").symlink_to(project / "test.py")
        dest = self.root / "dest"
        state.import_project(project, dest)
        self.assertEqual([p.name for p in (dest / "workspace").iterdir()], ["test.py"])
        self.assertEqual(repo_map(dest / "workspace"), "test.py A:1 b:2")
        (dest / "workspace/link").symlink_to(project)
        with self.assertRaises(ValueError):
            state.snapshot(dest, self.root / "exports")

    def test_finish_can_retry_failed_export(self):
        app = Session(self.root / "work", self.root / "out", "rev", self.root / "state")
        app.runtime.mkdir(parents=True)
        app.state.mkdir()
        with (
            patch("agent.launcher.snapshot", side_effect=ValueError),
            self.assertRaises(ValueError),
        ):
            app.finish()
        self.assertTrue(app.state.exists())
        self.assertTrue(app.finish().exists())
        self.assertFalse(app.state.exists())


class Model(Temp):
    def test_contract(self):
        target = {
            "general.architecture": b"muse-glimmer",
            "general.file_type": 14,
            "muse-glimmer.block_count": 52,
            "muse-glimmer.embedding_length": 6656,
            "tokenizer.ggml.tokens": b"vocab",
        }
        draft = {
            "general.architecture": b"dflash",
            "selector": True,
            "dflash.target_layers": [2, 14, 26, 38, 50],
            "dflash.embedding_length": 6656,
            "tokenizer.ggml.tokens": b"vocab",
            "dflash.block_size": 16,
        }
        paths = {"model": "target", "draft": "draft"}
        with patch.object(gguf, "metadata", side_effect=[target, draft]):
            gguf.validate(paths)
        for key, value in (
            ("selector", False),
            ("dflash.target_layers", [90]),
            ("dflash.embedding_length", 32),
            ("tokenizer.ggml.tokens", b"other"),
            ("dflash.block_size", 8),
        ):
            with (
                self.subTest(key=key),
                patch.object(gguf, "metadata", side_effect=[target, {**draft, key: value}]),
                self.assertRaises(ValueError),
            ):
                gguf.validate(paths)

    def test_no_silent_fallback(self):
        stores.write_json(self.root / "model-v2.json", {"model": stores.WEIGHTS["model"]})
        with self.assertRaisesRegex(ValueError, "draft"):
            stores.models(self.root)
        cmd = server.command("bin", {"model": "main", "draft": "other"}, 123)
        for expected in ["draft-dflash2", "--spec-draft-model", "--metrics", "127.0.0.1", "1,1"]:
            self.assertIn(expected, cmd)
        self.assertEqual(cmd[cmd.index("--spec-draft-n-max") + 1], "15")
        self.assertNotIn("--spec-type", server.command("bin", {"model": "main"}, 123))

    def test_bad_store(self):
        stores.write_json(self.root / "runtime-v2.json", {"lock": "wrong"})
        with self.assertRaisesRegex(ValueError, "lock"):
            stores.unpack_runtime(self.root, self.root / "rt")
        stores.write_json(self.root / "model-v2.json", {"model": {"filename": "other.gguf"}})
        with self.assertRaises(ValueError):
            stores.models(self.root, False)
        file = self.root / "bad.gguf"
        file.write_bytes(b"GGUF")
        with self.assertRaisesRegex(ValueError, "Truncated"):
            gguf.metadata(file)

    def test_download(self):
        src = self.root / "src"
        src.write_bytes(b"content")
        dest = self.root / "out"
        with self.assertRaises(ValueError):
            stores.download(src.as_uri(), dest, "0" * 64)
        self.assertFalse(dest.exists())
        stores.download(src.as_uri(), dest, stores.sha(src), 7)
        stores.download(src.as_uri(), dest, stores.sha(src), 7)
        self.assertEqual(dest.read_bytes(), src.read_bytes())

    def test_resume_ranges(self):
        part = self.root / "part"
        part.write_bytes(b"012")

        def serve(req, timeout):
            self.assertEqual(req.get_header("Range"), "bytes=3-5")
            response = io.BytesIO(b"345")
            response.status = 206
            response.headers = {"Content-Range": "bytes 3-5/6"}
            return response

        with patch.object(stores, "urlopen", side_effect=serve):
            stores.download_ranges("https://example.com", part, 6)
        self.assertEqual(part.read_bytes(), b"012345")

    def test_server_failure(self):
        srv = server.Server(Path("/bin/false"), {"model": "unused"}, self.root / "log", gpu=False)
        with self.assertRaisesRegex(RuntimeError, "startup failed"):
            srv.start(timeout=1)
        self.assertIsNone(srv.proc)


class Checks(Temp):
    def test_verify_never_executes(self):
        p = self.root / "test.py"
        p.write_text("raise SystemExit(1)")
        self.assertIn("passed", verify(p))
        p.write_text("return 3")
        with self.assertRaises(SyntaxError):
            verify(p)
        p = self.root / "test.json"
        p.write_text('{"invalid":}')
        with self.assertRaises(ValueError):
            verify(p)

    def test_grading(self):
        self.assertTrue(mini_eval.grade("json", '{"items":[1,2,3]}'))
        self.assertFalse(mini_eval.grade("json", '{"items":[3,1,2]}'))
        self.assertFalse(mini_eval.grade("json", "garbage"))
        self.assertTrue(mini_eval.grade("ru", "Апрель."))
        self.assertFalse(mini_eval.grade("arithmetic", "3467"))

    def test_compare(self):
        old = {
            "passed": 1,
            "acceptance": None,
            "cases": [{"case": "read", "passed": True, "seconds": 5, "tokens": 100}],
        }
        new = {
            "passed": 0,
            "acceptance": 0.5,
            "cases": [{"case": "read", "passed": False, "seconds": 3, "tokens": 120}],
        }
        report = mini_eval.compare(old, new)
        self.assertEqual(report["regressions"], ["read"])
        self.assertEqual(report["deltas"]["read"], {"seconds": -2, "tokens": 20})

    def test_release(self):
        path = self.root / "Launcher.ipynb"
        build(path)
        nb = json.loads(path.read_text())
        for c in nb["cells"][1:]:
            compile("".join(c["source"]), "launcher", "exec")
        assignment = ast.parse(nb["cells"][2]["source"][0]).body[0]
        bundle, digest, _ = ast.literal_eval(assignment.value)
        payload = base64.b64decode(bundle)
        self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            self.assertIn("agent/guard.ts", z.namelist())
            for asset in ("oppi.ts", "sandbox.py", "OPPI-LICENSE", "dataset.py", "web.py"):
                self.assertIn("agent/" + asset, z.namelist())
            self.assertIn("agent/chat.ts", z.namelist())
            for asset in ("chat.css", "chat.js", "chat.html", "kernel.js"):
                self.assertIn("agent/ui/" + asset, z.namelist())
            self.assertIn("skills/notebook/SKILL.md", z.namelist())
            self.assertIn("package-lock.json", z.namelist())
            for name in z.namelist():
                self.assertNotIn("node_modules", name)
                self.assertEqual(z.read(name), (stores.ROOT / name).read_bytes())
