"""Binary Comm, backpressure and real PTY. No external server or GPU."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent import tui
from agent.pi import configure
from agent.stores import ROOT


class Comm:
    def __init__(self):
        self.frames = []
        self.closed = False

    def send(self, data, buffers=None):
        self.frames.append((data, buffers))

    def on_close(self, handler):
        self.disconnect = handler

    def on_msg(self, handler):
        self.receive = handler

    def close(self):
        self.closed = True


def kernel():
    manager = SimpleNamespace(register_target=lambda *_: None)
    return SimpleNamespace(kernel=SimpleNamespace(comm_manager=manager))


@unittest.skipUnless((ROOT / "node_modules/.bin/pi").exists(), "run npm ci")
class Terminal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = configure(ROOT, Path(temp.name), 12345)
        with patch.object(tui, "get_ipython", kernel):
            self.term = tui.KaggleCommTerminalV3(*cfg)
        self.addCleanup(self.term.close)
        self.comm = Comm()

    def test_binary_and_fallback(self):
        self.term._comm = self.comm
        self.term._on_comm_msg({"content": {"data": {"t": "bin_ok", "ok": True}}})
        for _ in range(8):
            self.term._send_pty_chunk(b"\xff\xfe")
        self.assertTrue(self.term._need_backpressure())
        self.assertEqual(self.comm.frames[-1], ({"t": "o", "s": 8}, [b"\xff\xfe"]))
        self.term._handle_tx_ack(8)
        self.assertFalse(self.term._need_backpressure())
        self.term._on_comm_msg({"content": {"data": {"t": "bin_ok", "ok": False}}})
        self.term._send_pty_chunk(b"ok")
        self.assertEqual(self.comm.frames[-1], ({"t": "o", "s": 9, "b": "b2s="}, None))
        self.assertEqual(self.term.get_stats()["inflight_bytes"], 2)

    def test_final_pty_bytes_precede_a_single_exit_notice(self):
        reader, writer = os.pipe()
        self.term._master_fd = reader
        self.term._comm = self.comm
        self.term._use_binary = True
        with os.fdopen(writer, "wb") as stream:
            stream.write(b"last")
        self.term._read_loop()
        frames = [buffers[0] for _, buffers in self.comm.frames]
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0], b"last")
        self.assertIn(b"Pi exited", frames[1])

    def test_switch_drops_queued_events_and_stale_writes(self):
        callbacks = []
        self.term._loop = SimpleNamespace(
            is_running=lambda: True, call_soon_threadsafe=callbacks.append
        )
        self.term._comm = self.comm
        stopped = self.term._stop_evt
        self.term._send_pty_chunk(b"old")
        self.term._comm_send({"t": "chat", "kind": "exit"}, stopped=stopped)
        self.term.stop_pty()
        self.term._stop_evt = tui.threading.Event()
        for callback in callbacks:
            callback()
        self.assertFalse(self.comm.frames)
        self.assertEqual(self.term.get_stats()["inflight_bytes"], 0)
        reader, writer = os.pipe()
        self.term._master_fd = writer
        self.term._write_pty(b"old", stopped)
        self.term._write_pty(b"new")
        self.term.stop_pty()
        with os.fdopen(reader, "rb") as stream:
            self.assertEqual(stream.read(), b"new")

    def test_intentional_stop_has_no_banner(self):
        self.term._comm = self.comm
        reader, writer = os.pipe()
        self.term._master_fd = reader
        os.close(writer)
        self.term._stop_evt.set()
        self.term._read_loop()
        self.assertEqual(self.comm.frames, [])

    def test_history(self):
        folder = self.term.sessions
        header = {"type": "session", "id": "abc"}
        user = {
            "type": "message",
            "message": {"role": "user", "content": [{"type": "text", "text": "  О проекте\n"}]},
        }
        file = folder / "test.jsonl"
        file.write_text(json.dumps(header) + "\n" + json.dumps(user) + "\n")
        (folder / "link.jsonl").symlink_to(file)
        (folder / "bad.jsonl").write_text("unexpected")
        self.term._comm = self.comm
        items = self.term.history()
        self.assertEqual([(i["id"], i["title"]) for i in items], [("abc", "О проекте")])
        for key in ["link.jsonl", "../sessions/test.jsonl", "bad.jsonl"]:
            self.term._on_comm_msg({"content": {"data": {"t": "open_session", "key": key}}})
            self.assertEqual(self.comm.frames[-1][0]["kind"], "missing")
        self.assertIsNone(self.term._proc)

    def test_pi_pty(self):
        self.term._on_comm_open(self.comm, {"content": {"data": {"uid": self.term.uid}}})
        self.comm.receive({"content": {"data": {"t": "bin_ok", "ok": True}}})
        proc = self.term._proc
        self.assertEqual(self.comm.frames[0][1], [b"PING"])
        until = time.monotonic() + 20
        while time.monotonic() < until:
            self.term._handle_tx_ack(self.term.get_stats()["tx_seq"])
            data = b"".join(buffers[0] for _, buffers in self.comm.frames if buffers)
            if (
                any(d.get("kind") == "ready" for d, _ in self.comm.frames)
                or proc.poll() is not None
            ):
                break
            time.sleep(0.1)
        self.assertIsNone(proc.poll(), data[-800:])
        self.assertTrue(any(d.get("kind") == "ready" for d, _ in self.comm.frames), data[-1000:])
        self.assertNotIn(b"Failed to load", data)
        self.term.close()
        self.assertIsNotNone(proc.poll())
        self.assertTrue(self.comm.closed)

    def test_html(self):
        with patch.object(tui, "display") as display:
            self.term.show()
            html = display.call_args.args[0].data
        self.assertIn("createComm", html)
        self.assertIn("bin_probe", html)
        self.assertNotIn("cdn.jsdelivr.net", html)
        self.assertGreater(len(html), 200000)


class Composer(unittest.TestCase):
    def test_submit(self):
        body, enter = tui._build_submit_sequence("тест\r\n123", True)
        self.assertEqual(body[0], "\x1b[200~тест\n123\x1b[201~".encode())
        self.assertEqual(enter[0], b"\r")
