import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent import dataset, web
from agent.launcher import Session
from agent.pi import configure
from agent.stores import ROOT

REF = "tester/agent-state"


class StateService(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api = Mock()
        self.api.get_config_value.return_value = "tester"
        self.api.dataset_status.return_value = "ready"
        self.api.dataset_create_new.return_value.status = "ok"
        self.api.dataset_create_version.return_value.status = "ok"

    def test_api_round_trip(self):
        data = b"private bytes"
        (self.root / dataset.FILE).write_bytes(data)

        def download(ref, name, path, **kwargs):
            self.assertEqual(ref, f"{REF}/1")
            (Path(path) / name).write_bytes(data)

        self.api.dataset_download_file.side_effect = download
        with patch.object(dataset, "current", side_effect=[0, 1, 1]), patch("time.sleep"):
            self.assertEqual(dataset.transfer(self.api, REF, self.root, 0), 1)
            self.assertIs(self.api.dataset_create_new.call_args.kwargs["public"], False)
            self.assertEqual(dataset.transfer(self.api, REF, self.root, None), 1)

    def test_retry_after_upload_timeout(self):
        data = b"earlier upload"
        (self.root / dataset.FILE).write_bytes(data)

        def download(ref, name, path, **kwargs):
            (Path(path) / name).write_bytes(data)

        self.api.dataset_download_file.side_effect = download
        with patch.object(dataset, "current", return_value=2):
            self.assertEqual(dataset.transfer(self.api, REF, self.root, 1), 2)
        self.api.dataset_create_version.assert_not_called()

    def test_version_readback_required(self):
        (self.root / dataset.FILE).write_bytes(b"expected")

        def corrupt(ref, name, path, **kwargs):
            (Path(path) / name).write_bytes(b"unexpected")

        self.api.dataset_download_file.side_effect = corrupt
        with patch.object(dataset, "current", side_effect=[1, 2]), patch("time.sleep"):
            with self.assertRaisesRegex(ValueError, "mismatch"):
                dataset.transfer(self.api, REF, self.root, 1)
            self.api.dataset_create_version.assert_called_once()

    def test_public_conflict_owner(self):
        module = "kagglesdk.datasets.types.dataset_api_service"
        client = Mock()
        self.api.build_kaggle_client.return_value = unittest.mock.MagicMock()
        self.api.build_kaggle_client.return_value.__enter__.return_value = client
        info = client.datasets.dataset_api_client.get_dataset.return_value
        info.ref, info.is_private, info.current_version_number = REF, False, 3
        with patch.dict(sys.modules, {module: Mock()}):
            with self.assertRaisesRegex(ValueError, "private"):
                dataset.transfer(self.api, REF, self.root, 2)
            info.is_private = True
            with self.assertRaisesRegex(ValueError, "changed"):
                dataset.transfer(self.api, REF, self.root, 1)
            with self.assertRaisesRegex(ValueError, "own"):
                dataset.transfer(self.api, "someone/agent-state", self.root, 1)
        self.api.dataset_create_version.assert_not_called()

    def test_secret_only_on_worker_stdin(self):
        secret = "sentinel-test-token"
        client = Mock()
        client.UserSecretsClient.return_value.get_secret.return_value = secret
        (self.root / "version").write_text("1")
        with patch.dict(sys.modules, {"kaggle_secrets": client}), patch("subprocess.run") as run:
            run.return_value.returncode = 0
            self.assertEqual(dataset.sync(REF, self.root), 1)
            args, kw = run.call_args
            self.assertIn(secret, kw.pop("input"))
            self.assertNotIn(secret, str((args, kw)))
            self.assertNotIn(secret, str(os.environ))
            self.assertNotIn(secret, str(configure(ROOT, self.root, 1)))

    def test_launcher_restore_and_retry(self):
        def session():
            app = Session(self.root / "work", self.root / "out", "rev", self.root / "state")
            app.runtime.mkdir(parents=True)
            return app

        def store(ref, folder, version=None):
            if version is not None:
                self.saved = (folder / dataset.FILE).read_bytes()
                return version + 1
            if hasattr(self, "saved"):
                (folder / dataset.FILE).write_bytes(self.saved)
                return 1
            return 0

        with patch.object(dataset, "sync", side_effect=store):
            app = session()
            app.load_state(REF, None, None)
            file = app.state / "workspace/test.py"
            file.parent.mkdir()
            file.write_text("x = 42")
            with (
                patch.object(dataset, "sync", side_effect=RuntimeError),
                self.assertRaises(RuntimeError),
            ):
                app.finish()
            self.assertTrue(file.exists())
            self.assertIn("verified", app.finish())
            self.assertFalse(app.output.exists())
            new = session()
            new.load_state(REF, None, None)
            self.assertEqual(file.read_text(), "x = 42")
            self.assertEqual(new.version, 1)
            with self.assertRaises(ValueError):
                new.load_state("tester/another", None, None)


class Web(unittest.TestCase):
    def test_bounded_provider(self):
        data = {
            "results": [
                {
                    "url": "https://example.org",
                    "title": "test",
                    "content": "x" * 9000,
                    "raw_content": "y" * 9000,
                }
            ]
            * 5
        }
        for name, args in [("search", {"query": "q"}), ("fetch", {"url": "https://example.org"})]:
            msg = {"method": "tools/call", "params": {"name": name, "arguments": args}}
            with patch.object(
                web, "urlopen", return_value=io.BytesIO(json.dumps(data).encode())
            ) as send:
                text = web.request(msg, "https://provider.test")["content"][0]["text"]
                self.assertIn("Untrusted", text)
                self.assertLessEqual(len(text), web.LIMIT)
                self.assertEqual(text.count("test"), 3 if name == "search" else 0)
                self.assertEqual(send.call_args.args[0].host, "provider.test")
            with patch.object(web, "urlopen", return_value=io.BytesIO(b"x" * (web.MAX_BYTES + 1))):
                self.assertTrue(web.request(msg, "https://provider.test")["isError"])

    def test_bad_provider(self):
        for url in [
            "file:///tmp",
            "http://example.org",
            "https://key@example.org",
            "https://example.org?token",
        ]:
            with self.assertRaises(ValueError):
                web.endpoint(url)
