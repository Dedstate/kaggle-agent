import ast
import base64
import hashlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from agent import gguf, server, state, stores
from agent.launcher import Session, launch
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
        (src / "agent").mkdir()
        for name in ("agent/auth.json", "agent/models.json", "workspace/.env", "workspace/a.key"):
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

    def test_project_import(self):
        project = self.root / "source"
        project.mkdir()
        (project / "secret.pem").write_text("private")
        (project / ".env").write_text("private")
        (project / "test.py").write_text("class A: pass\nasync def b(): pass")
        (project / "linked.py").symlink_to(project / "test.py")
        dest = self.root / "dest"
        state.import_project(project, dest)
        self.assertEqual([p.name for p in (dest / "workspace").iterdir()], ["test.py"])
        (dest / "workspace/link").symlink_to(project)
        with self.assertRaises(ValueError):
            state.snapshot(dest, self.root / "exports")

    def test_finish_can_retry_failed_export(self):
        app = Session(self.root / "work", self.root / "out", self.root / "state")
        (app.work / "runtime").mkdir(parents=True)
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
    def test_gguf_vocabulary_and_selector(self):
        def string(value):
            return struct.pack("<Q", len(value)) + value

        vocab = string(b"a") + string(b"bc")
        file = self.root / "sample.gguf"
        file.write_bytes(
            struct.pack("<4sIQQ", b"GGUF", 3, 1, 1)
            + string(b"tokenizer.ggml.tokens")
            + struct.pack("<IIQ", 9, 8, 2)
            + vocab
            + string(b"selector_hidden.weight")
            + struct.pack("<IQIQ", 1, 32, 0, 0)
        )
        info = gguf.metadata(file)
        self.assertEqual(info["tokenizer.ggml.tokens"], hashlib.sha256(vocab).digest())
        self.assertTrue(info["selector"])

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
        for expected in ["draft-dflash2", "--spec-draft-model", "127.0.0.1", "1,1"]:
            self.assertIn(expected, cmd)
        self.assertEqual(cmd[cmd.index("--spec-draft-n-max") + 1], "15")
        for key, value in {
            "--ctx-size": "262144",
            "--parallel": "1",
            "--reasoning-effort": "high",
            "--reasoning-format": "deepseek",
            "--cache-type-k": "f16",
            "--cache-type-v": "f16",
            "--spec-draft-type-k": "f16",
            "--spec-draft-type-v": "f16",
        }.items():
            self.assertEqual(cmd[cmd.index(key) + 1], value)
        self.assertNotIn("--reasoning-budget", cmd)

    def test_bad_store(self):
        stores.write_json(self.root / "runtime-v3.json", {"locks": {}})
        with self.assertRaisesRegex(ValueError, "lock"):
            stores.unpack_runtime(self.root, self.root / "rt")
        stores.write_json(self.root / "model-v2.json", {"model": {"filename": "other.gguf"}})
        with self.assertRaises(ValueError):
            stores.models(self.root)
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

    def test_server_retries_until_expected_model_is_ready(self):
        srv = server.Server(Path("bin"), {"model": "main", "draft": "draft"}, self.root / "log")
        replies = [
            ConnectionRefusedError(),
            {"status": "loading"},
            {"status": "ok"},
            {"data": [{"id": "muse-glimmer"}]},
        ]
        with (
            patch("agent.server.subprocess.Popen") as process,
            patch("agent.server.api", side_effect=replies),
            patch("agent.server.time.sleep") as sleep,
        ):
            process.return_value.poll.return_value = None
            srv.start()
            self.assertEqual(sleep.call_count, 2)
            srv.stop()
            process.return_value.terminate.assert_called_once()

    def test_server_failure(self):
        srv = server.Server(
            Path("/bin/false"), {"model": "unused", "draft": "draft"}, self.root / "log"
        )
        with self.assertRaisesRegex(RuntimeError, "startup failed"):
            srv.start(timeout=1)
        self.assertIsNone(srv.proc)


class Checks(Temp):
    def test_launcher(self):
        for action in ("runtime", "model"):
            with patch(f"agent.launcher.prepare_{action}") as prepare:
                launch(action, output=self.root)
                prepare.assert_called_once_with(self.root / action)
        with self.assertRaises(ValueError):
            launch("chat", project="project", archive="archive", output=self.root)
        with (
            patch("agent.launcher.require_t4", side_effect=RuntimeError("T4")),
            self.assertRaisesRegex(RuntimeError, "T4"),
        ):
            launch("chat", output=self.root)

    def test_chat_interrupt_closes_processes_and_keeps_state(self):
        work = self.root / "work"
        work.mkdir()
        state = self.root / "kaggle-agent-oppi"
        with (
            patch("agent.launcher.require_t4"),
            patch("agent.launcher.tempfile.mkdtemp", return_value=str(work)),
            patch("agent.launcher.find_stores", return_value=(self.root, self.root)),
            patch("agent.launcher.unpack_runtime"),
            patch("agent.launcher.models"),
            patch("agent.launcher.preflight"),
            patch("agent.launcher.Server") as server_cls,
            patch("agent.tui.KaggleCommTerminalV3") as terminal_cls,
        ):
            terminal_cls.return_value.show.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                launch("chat", inputs=self.root, output=self.root)
            terminal_cls.return_value.close.assert_called_once()
            server_cls.return_value.stop.assert_called_once()
        self.assertTrue((state / "workspace").is_dir())
        self.assertFalse(work.exists())

    def test_upstream_files(self):
        # huggingface/oppi 75244224628a5881d79fd652ff1b0133a7308c80
        for path, digest in {
            "vendor/oppi/extension/oppi.ts": "c59ff4f645144958219abdc3c3352c6968fff08fb867cd05d9bd84785b80f4f1",
            "package.json": "15f4f4398bda270af484654a16c87b159a7ae628673f343db6e597388cafcb79",
            "package-lock.json": "9154f38696b4b4075458a869cf8912b3d7dea0906a3cebdb7a4149711577029a",
        }.items():
            self.assertEqual(stores.sha(stores.ROOT / path), digest)

    def test_release(self):
        path = self.root / "releases/Kaggle_Launcher.ipynb"
        build(path)
        nb = json.loads(path.read_text())
        for c in nb["cells"][1:]:
            compile("".join(c["source"]), "launcher", "exec")
        assignment = ast.parse(nb["cells"][2]["source"][0]).body[0]
        bundle, digest, _ = ast.literal_eval(assignment.value)
        payload = base64.b64decode(bundle)
        self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            self.assertIn("vendor/oppi/extension/oppi.ts", z.namelist())
            self.assertIn("LICENSE", z.namelist())
            self.assertIn("vendor/oppi/LICENSE", z.namelist())
            self.assertIn("agent/ui/package-lock.json", z.namelist())
            self.assertIn("agent/chat.ts", z.namelist())
            for asset in ("chat.css", "chat.js", "chat.html", "kernel.js", "widget.js"):
                self.assertIn("agent/ui/" + asset, z.namelist())
            self.assertIn("package-lock.json", z.namelist())
            for name in z.namelist():
                self.assertNotIn("node_modules", name)
                self.assertEqual(z.read(name), (stores.ROOT / name).read_bytes())
