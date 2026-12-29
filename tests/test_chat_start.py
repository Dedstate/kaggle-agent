"""Chat startup barriers, integrity choices and the first real Pi turn."""

import io
import os
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_integration import Model, ThreadingHTTPServer
from test_tui import Comm, kernel

from agent import launcher, pi, server, stores, tui
from agent.profiling import PROMPT, ChatClock, MemoryMonitor
from agent.timings import inference_times


class Startup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_hash_modes_and_trust_boundary(self):
        specs = {}
        for role in ("model", "draft"):
            file = self.root / role
            file.write_bytes(b"GGUFtest")
            specs[role] = dict(filename=role, size=8, sha256=stores.sha(file))
        manifest = self.root / stores.MODEL_MANIFEST
        stores.write_json(manifest, specs)
        with patch.object(stores, "WEIGHTS", specs), patch.object(stores, "validate") as validate:
            times = {}
            stores.models(manifest, times, check="parallel")
            self.assertTrue({"draft_sha256", "model_sha256"} <= times.keys())
            (self.root / "model").write_bytes(b"GGUFfail")
            with self.assertRaisesRegex(ValueError, "Corrupt model"):
                stores.models(manifest, check="parallel")
            with self.assertRaises(ValueError):
                stores.models(manifest, check="fast")
            # Unchanged size and metadata cannot detect this. No weight SHA in trusted mode.
            times = {}
            with patch("agent.stores.hashlib.sha256", side_effect=AssertionError):
                stores.models(manifest, times, check="trusted")
            self.assertIsNone(times["weights_sha256"])
            self.assertEqual(validate.call_count, 2)
            validate.side_effect = ValueError("invalid GGUF")
            with self.assertRaisesRegex(ValueError, "invalid GGUF"):
                stores.models(manifest, check="trusted")
            (self.root / "draft").write_bytes(b"short")
            with self.assertRaisesRegex(ValueError, "size"):
                stores.models(manifest, check="trusted")
            stores.write_json(manifest, {**specs, "model": {}})
            with self.assertRaisesRegex(ValueError, "revision"):
                stores.models(manifest, check="trusted")

    def test_doctor_always_checks(self):
        with (
            patch("agent.launcher.find_stores", return_value=(self.root, self.root)),
            patch("agent.launcher.unpack_runtime"),
            patch("agent.launcher.models", side_effect=ValueError("Corrupt")) as models,
            self.assertRaisesRegex(ValueError, "Corrupt"),
        ):
            launcher.launch("doctor", weight_check="trusted", output=self.root)
        self.assertEqual(models.call_args.kwargs.get("check", "full"), "full")

    def test_runtime_formats_and_extraction(self):
        archive = self.root / "pi.tgz"
        with tarfile.open(archive, "w:gz") as tf:
            for name in (
                "node_modules/pi.js",
                "node_modules/pi.js.map",
                "node_modules/pi.d.ts",
                "agent/ui/node_modules/xterm.js",
                "llama-b13735/llama-server",
            ):
                tf.addfile(tarfile.TarInfo(name), io.BytesIO())
        for legacy in (False, True):
            locks = stores.locks()
            if legacy:
                locks["agent/ui"] = stores.sha(stores.ROOT / "agent/ui/package-lock.json")
            stores.write_json(
                self.root / stores.RUNTIME_MANIFEST,
                dict(locks=locks, files={"pi.tgz": stores.sha(archive)}),
            )
            dest = self.root / str(legacy)
            rt = stores.Runtime(self.root, dest, {}, threading.Event())
            rt.extract("pi.tgz", "pi", dest)
            self.assertEqual(
                [p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()],
                ["node_modules/pi.js"],
            )
        archive.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "digest"):
            rt.extract("pi.tgz", "pi", dest)

    def test_offline_search_tool_archives(self):
        specs = {}
        for binary in ("fd", "rg"):
            name = f"{binary}-test.tar.gz"
            archive = self.root / name
            with tarfile.open(archive, "w:gz") as tf:
                for filename, payload in ((binary, b"binary"), ("LICENSE", b"license")):
                    member = tarfile.TarInfo(f"{name.removesuffix('.tar.gz')}/{filename}")
                    member.size = len(payload)
                    tf.addfile(member, io.BytesIO(payload))
            specs[name] = (binary, "unused", stores.sha(archive), ("LICENSE",))
        files = {"pi.tgz": "unused", **{name: spec[2] for name, spec in specs.items()}}
        manifest = self.root / stores.RUNTIME_MANIFEST
        with patch.object(stores, "SEARCH_TOOLS", specs):
            stores.write_json(manifest, dict(locks=stores.locks(), files=files))
            dest = self.root / "new"
            rt = stores.Runtime(self.root, dest, {}, threading.Event())
            self.assertTrue(rt.has_search_tools)
            for name, (binary, _, _, _) in specs.items():
                rt.extract(name, binary, dest)
                path = stores.node_bin(dest) / binary
                self.assertEqual(path.read_bytes(), b"binary")
                self.assertEqual(path.stat().st_mode & 0o777, 0o755)
                self.assertEqual((dest / "search-tool-licenses" / binary / "LICENSE").read_bytes(), b"license")
            first = next(iter(specs))
            (self.root / first).write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "digest"):
                rt.extract(first, "test", dest)
            del files[first]
            stores.write_json(manifest, dict(locks=stores.locks(), files=files))
            with self.assertRaisesRegex(ValueError, "incomplete"):
                stores.Runtime(self.root, self.root / "partial", {}, threading.Event())
            stores.write_json(manifest, dict(locks=stores.locks(), files={"pi.tgz": "unused"}))
            self.assertFalse(stores.Runtime(self.root, self.root / "legacy", {}, threading.Event()).has_search_tools)

    def test_pipeline_and_interrupt(self):
        # Preflight depends on workspace and Pi, but must overlap a loading server.
        loading = threading.Event()
        stopped = threading.Event()

        def start(*, cancel):
            loading.set()
            self.assertTrue(cancel.wait(3))
            stopped.set()

        def preflight(*args, **kwargs):
            self.assertTrue(loading.wait(3))
            raise KeyboardInterrupt

        with (
            patch("agent.launcher.require_t4"),
            patch("agent.launcher.tempfile.gettempdir", return_value=str(self.root)),
            patch("agent.launcher.find_stores", return_value=(self.root, self.root)),
            patch("agent.launcher.Runtime") as runtime,
            patch("agent.launcher.models"),
            patch("agent.launcher.Server") as srv,
            patch("agent.launcher.preflight", side_effect=preflight),
            self.assertRaises(KeyboardInterrupt),
        ):
            srv.return_value.start.side_effect = start
            runtime.return_value.dest = self.root
            runtime.return_value.unpack_agent.side_effect = lambda: self.assertTrue(loading.wait(3))
            launcher.launch("chat", output=self.root)
        self.assertTrue(stopped.is_set())
        srv.return_value.stop.assert_called_once()
        self.assertFalse(list(self.root.glob("ka-*")))

    def test_failed_checks_block_server(self):
        with (
            patch("agent.launcher.require_t4"),
            patch("agent.launcher.tempfile.gettempdir", return_value=str(self.root)),
            patch("agent.launcher.find_stores", return_value=(self.root, self.root)),
            patch("agent.launcher.Runtime"),
            patch("agent.launcher.models", side_effect=ValueError("Corrupt")),
            patch("agent.launcher.Server") as srv,
            patch("agent.launcher.preflight"),
            self.assertRaisesRegex(ValueError, "Corrupt"),
        ):
            launcher.launch("chat", output=self.root)
        srv.assert_not_called()

    def test_cancel_real_server_process(self):
        srv = server.Server(Path("/bin/sleep"), {"model": "x", "draft": "y"}, self.root / "log")
        srv.argv = ["/bin/sleep", "60"]
        cancel = threading.Event()

        def cancel_start():
            cancel.set()
            return False

        with (
            patch.object(srv, "_ready", side_effect=cancel_start),
            self.assertRaises(CancelledError),
        ):
            srv.start(cancel=cancel)
        self.assertIsNone(srv.proc)

    def test_cancel_preflight_reaps_child(self):
        package = self.root / "node_modules/@earendil-works/pi-coding-agent"
        package.mkdir(parents=True)
        stores.write_json(package / "package.json", dict(version=pi.PI_VERSION, bin={"pi": "cli"}))
        cli = self.root / "node_modules/.bin/pi"
        cli.parent.mkdir()
        script = package / "cli"
        script.write_text("#!/bin/sh\nexec sleep 60\n")
        script.chmod(0o755)
        cli.symlink_to(package / "cli")
        cancel = threading.Event()
        cancel.set()
        spawned = []
        popen = subprocess.Popen

        def spawn(*args, **kwargs):
            spawned.append(popen(*args, **kwargs))
            return spawned[-1]

        with (
            patch("agent.pi.subprocess.Popen", side_effect=spawn),
            self.assertRaises(CancelledError),
        ):
            pi.preflight([str(cli)], self.root, {}, cancel=cancel)
        self.assertIsNotNone(spawned[0].returncode)

    def test_b13735_modes(self):
        for mode in ("auto", "mmap", "none"):
            for warmup in (True, False):
                cmd = server.command(
                    "bin",
                    {"model": "m", "draft": "d"},
                    1,
                    load_mode=mode,
                    warmup=warmup,
                    trace=True,
                )
                self.assertEqual(cmd[cmd.index("--load-mode") + 1], mode)
                self.assertEqual("--no-warmup" in cmd, not warmup)
                self.assertEqual(cmd[cmd.index("--verbosity") + 1], "4")
                self.assertIn("draft-dflash2", cmd)
        with self.assertRaises(ValueError):
            server.command("bin", {}, 1, load_mode="no-mmap")

    def test_log_windows(self):
        log = self.root / "llama.log"
        log.write_text("""0.01.000.000 I srv load_model: loading model 'main'
0.02.000.000 I load_tensors: loading model tensors, this can take a while... (load_mode = mmap)
0.06.000.000 I llama_context: constructing llama_context
0.07.000.000 I llama_kv_cache: CUDA1 KV buffer size = 123.40 MiB
0.08.000.000 I sched_reserve: reserve took 150.06 ms, sched copies = 1
0.09.000.000 I cmn common_init_: warming up the model with an empty run
0.10.000.000 I common_speculative_init_result: loading draft model 'draft'
0.11.000.000 I load_tensors: loading model tensors (load_mode = none)
0.11.500.000 I llama_context: constructing llama_context
slot print_timings: prompt eval time =  456.00 ms /  122 tokens (x)
slot print_timings: eval time =  23.00 ms /  12 tokens (1.1 ms per token, 25.10 tokens per second)
slot print_timings: draft acceptance = 0.60000 (   12 accepted /    20 generated)
""")
        t = inference_times(log)
        self.assertEqual(t["target_tensor_to_context"], 4)
        self.assertEqual(t["draft_tensor_to_context"], 0.5)
        self.assertEqual(t["target_load_mode"], "mmap")
        self.assertEqual(t["draft_load_mode"], "none")
        self.assertEqual(t["warmup_to_draft"], 1)
        self.assertEqual(t["buffers_mib"], [["target", "CUDA1", "KV", 123.4]])
        self.assertAlmostEqual(t["target_reserve"], 0.15006)
        self.assertIsNone(t["dflash_init"])
        self.assertEqual(t["draft_accepted"], 12)
        self.assertEqual(t["decode_tps"], 25.1)

    def test_memory(self):
        monitor = MemoryMonitor(
            SimpleNamespace(server=SimpleNamespace(proc=SimpleNamespace(pid=os.getpid())))
        )
        with patch(
            "agent.profiling.subprocess.check_output",
            side_effect=[
                "0, T4, 570, 1, 15000\n1, T4, 570, 9, 15000",
                "0, T4, 570, 4, 15000\n1, T4, 570, 3, 15000",
            ],
        ):
            monitor.sample()
            monitor.sample()
        self.assertEqual(monitor.stats["gpu0_peak_mib"], 4)
        self.assertEqual(monitor.stats["gpu1_peak_mib"], 9)
        self.assertGreater(monitor.stats["server_peak_rss_mib"], 0)

    def test_manual_clock(self):
        clock = ChatClock(10)
        with patch("agent.profiling.perf_counter", side_effect=[11, 12, 13, 14, 15, 16]):
            self.assertFalse(clock.observe({"kind": "ready"}))
            clock.submitted()
            clock.observe(dict(kind="thinking_delta", text="hmm"))
            clock.observe(dict(kind="delta", text=""))
            clock.observe(dict(kind="delta", text="answer"))
            clock.observe(dict(kind="idle"))
        clock.observe(dict(kind="delta", text="later"))
        self.assertEqual(clock.times["first_delta_at"], 3)
        self.assertEqual(clock.times["first_reasoning_at"], 3)
        self.assertEqual(clock.times["first_answer_at"], 5)
        self.assertEqual(clock.times["prompt_to_answer"], 3)

    @unittest.skipUnless((stores.ROOT / "node_modules/.bin/pi").exists(), "run npm ci")
    def test_automatic_prompt_through_real_pi(self):
        model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        model.requests, model.script, model.answer = [], [], "346"
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        threading.Thread(target=model.serve_forever, daemon=True).start()
        session = launcher.Session(
            self.root, self.root, self.root, ChatClock(time.perf_counter(), "cold")
        )
        with patch.object(tui, "get_ipython", kernel):
            term = tui.KaggleCommTerminalV3(
                *pi.configure(stores.ROOT, self.root, model.server_port)
            )
        self.addCleanup(session.stop)
        session.term = term
        term.clock = session.clock
        term._on_comm_open(Comm(), {"content": {"data": {"uid": term.uid}}})
        self.assertTrue(session.clock.done.wait(20))
        times = session.timings()
        self.assertEqual(times["turn_status"], "complete")
        self.assertGreater(times["first_answer_at"], times["chat_ready_at"])
        self.assertFalse(term.clock.observe({"kind": "ready"}))
        self.assertEqual(len(model.requests), 1)
        self.assertIn(PROMPT, str(model.requests[0]["messages"]))
