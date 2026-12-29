"""Regression cases for interrupted starts, checksums and b13735 logs."""

import contextlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import gguf, launcher, state, stores
from agent.timings import inference_times


class Startup(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_finish_interrupted_during_cleanup(self):
        session = launcher.Session(self.root / "work", self.root / "output", self.root / "state")
        (session.work / "runtime").mkdir(parents=True)
        (session.state / "workspace").mkdir(parents=True)
        (session.state / "workspace/edited").write_text("saved")
        with (
            patch("agent.launcher.shutil.rmtree", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            session.finish()
        archive = session.finish()
        self.assertEqual(list(archive.parent.iterdir()), [archive])
        state.restore(archive, self.root / "restored")
        self.assertEqual((self.root / "restored/workspace/edited").read_text(), "saved")

    def test_import_report_and_retry_keeps_edits(self):
        project = self.root / "source"
        project.mkdir()
        (project / "ok").write_bytes(b"hello\r\n")
        for name, content in (
            (".env", b"private"),
            ("big", b"x" * (state.MAX_PROJECT_FILE_BYTES + 1)),
            ("binary", b"abc\0"),
            ("bad", b"\xff"),
        ):
            (project / name).write_bytes(content)
        root = self.root / "work"
        with contextlib.redirect_stdout(io.StringIO()) as output:
            state.open_workspace(root, None, project)
        self.assertIn("Skipped 4", output.getvalue())
        for reason in ("excluded", "over 512 KiB", "binary", "invalid UTF-8"):
            self.assertIn(reason, output.getvalue())
        self.assertNotIn("private", output.getvalue())
        file = root / "workspace/ok"
        self.assertEqual(file.read_bytes(), b"hello\r\n")
        file.write_text("changed")
        state.open_workspace(root, None, project)
        with self.assertRaises(FileExistsError):
            state.open_workspace(root, None, self.root / "different")
        self.assertEqual(file.read_text(), "changed")

    def test_retry_after_interrupted_restore(self):
        (self.root / "src/workspace").mkdir(parents=True)
        (self.root / "src/workspace/example").write_text("initial")
        archive = state.snapshot(self.root / "src", self.root)
        root = self.root / "kaggle-agent-oppi"
        file = root / "workspace/example"
        with (
            patch("agent.launcher.require_t4"),
            patch("agent.launcher.find_stores", return_value=(self.root, self.root)),
            patch("agent.launcher.Runtime"),
            patch("agent.launcher.models"),
            patch("agent.launcher.Server"),
            patch("agent.tui.KaggleCommTerminalV3"),
            patch("agent.launcher.preflight", side_effect=[KeyboardInterrupt, None]),
            patch("agent.launcher.tempfile.gettempdir", return_value=str(self.root)),
        ):
            with self.assertRaises(KeyboardInterrupt):
                launcher.launch("chat", archive=archive, output=self.root)
            file.write_text("changed")
            again = launcher.launch("chat", archive=archive, output=self.root)
            self.addCleanup(again.stop)
            self.assertEqual(file.read_text(), "changed")
            self.assertTrue((root / "sessions").is_dir())

    def test_array_metadata_unknown_even_when_empty(self):
        for key in (b"other", b"dflash.target_layers"):
            for kind in (9, 99):
                path = self.root / "bad"
                path.write_bytes(
                    struct.pack("<4sIQQQ", b"GGUF", 3, 0, 1, len(key))
                    + key
                    + struct.pack("<IIQ", 9, kind, 0)
                )
                with self.assertRaisesRegex(ValueError, "array type"):
                    gguf.metadata(path)

    def test_single_scan_and_optional_model(self):
        rt = self.root / "runtime"
        rt.mkdir()
        (rt / stores.RUNTIME_MANIFEST).touch()
        self.assertEqual(stores.find_stores(self.root, optional_model=True)[1], None)
        with self.assertRaisesRegex(ValueError, "found 0"):
            stores.find_stores(self.root)
        for folder in (rt, self.root):
            (folder / stores.MODEL_MANIFEST).touch()
        with self.assertRaisesRegex(ValueError, "found 2"):
            stores.find_stores(self.root, optional_model=True)

    def test_full_hash_on_each_launch(self):
        specs = {}
        for role in ("model", "draft"):
            file = self.root / role
            file.write_bytes(b"GGUFtest")
            specs[role] = dict(filename=role, size=8, sha256=stores.sha(file))
        (self.root / stores.MODEL_MANIFEST).write_text(json.dumps(specs))
        with patch.object(stores, "WEIGHTS", specs), patch.object(stores, "validate") as check:
            times = {}
            stores.models(self.root, times)
            self.assertEqual(times["weight_check"], "full")
            self.assertTrue(
                {"weights_sha256", "gguf_metadata", "model_sha256", "draft_sha256"} <= times.keys()
            )
            (self.root / "draft").write_bytes(b"GGUFfail")
            with self.assertRaisesRegex(ValueError, "Corrupt draft"):
                stores.models(self.root)
            check.assert_called_once()

    def test_startup_log_and_first_real_prefill(self):
        log = self.root / "llama.log"
        log.write_text(
            "0.59.500.000 I srv load_model: loading model 'main'\n"
            "1.01.250.000 I common_speculative_init_result: loading draft model 'draft'\n"
            "1.01.500.000 I spec: adding speculative implementation 'draft-dflash2'\n"
            "1.02.000.000 I srv load_model: prompt sharing between slots is disabled: single slot\n"
        )
        self.assertEqual(
            inference_times(log),
            dict(model_load=1.75, dflash_init=0.75, dflash_to_slots=0.5, first_prefill=None),
        )
        with log.open("a") as out:
            out.write(
                "slot print_timings: prompt eval time =  456.00 ms /  122 tokens (x)\n"
                "slot print_timings: prompt eval time =  999.00 ms /  123 tokens (x)\n"
            )
        self.assertEqual(inference_times(log)["first_prefill"], 0.456)
        self.assertEqual(inference_times(log)["prefill_tokens"], 122)
