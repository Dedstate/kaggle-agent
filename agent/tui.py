"""Chat and terminal views of one Pi session over Jupyter Comm."""

import asyncio
import base64
import collections
import contextlib
import fcntl
import json
import os
import pty
import re
import select
import signal
import socket
import struct
import subprocess
import termios
import threading
import time
import uuid
from pathlib import Path

from IPython import get_ipython
from IPython.display import HTML, display

from .inference import CONTEXT

DEFAULT_COLS = 100
DEFAULT_ROWS = 30
TITLE_CHARS = 100
SUBMIT_DELAY = 0.035
MULTILINE_DELAY = 0.04
PASTE_DELAY = 0.06


def _update_bracketed_paste_state(chunk: bytes, current: bool) -> bool:
    idx_on = chunk.rfind(b"\x1b[?2004h")
    idx_off = chunk.rfind(b"\x1b[?2004l")
    if idx_on == -1 and idx_off == -1:
        return current
    return idx_on > idx_off


def _build_submit_sequence(text: str, bracketed_paste: bool) -> list[tuple[bytes, float]]:
    # Pi needs time to process pasted input before the final Enter.
    enter = (b"\r", 0.0)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized:
        return [enter]
    if "\n" not in normalized:
        return [(normalized.encode(), SUBMIT_DELAY), enter]
    if bracketed_paste:
        body = b"\x1b[200~" + normalized.encode() + b"\x1b[201~"
        return [(body, PASTE_DELAY), enter]
    return [(normalized.replace("\n", "\r").encode(), MULTILINE_DELAY), enter]


def _history_item(path: Path) -> dict | None:
    with path.open() as stream:
        header = json.loads(stream.readline())
        if header.get("type") != "session":
            return None
        for line in stream:
            message = json.loads(line).get("message", {})
            if message.get("role") != "user":
                continue
            text = message.get("content", "")
            if isinstance(text, list):
                text = " ".join(part.get("text", "") for part in text if part.get("type") == "text")
            return {
                "title": " ".join(text.split())[:TITLE_CHARS],
                "key": path.name,
                "id": header.get("id"),
                "time": int(path.stat().st_mtime * 1000),
            }
    return None


class KaggleCommTerminalV3:
    TARGET_NAME = "kaggle_pi_tui_comm_v3"
    COALESCE_MS = 0.016  # Legacy name, measured in seconds like time.monotonic().
    MAX_CHUNK_BYTES = 16 * 1024
    HIGH_WATERMARK = 64 * 1024
    LOW_WATERMARK = 16 * 1024
    MAX_INFLIGHT_CHUNKS = 8
    BINARY_HEADER_BYTES = 20
    BASE64_HEADER_BYTES = 24
    READ_TIMEOUT = 0.05
    IO_RETRY_INTERVAL = 0.1
    SMALL_CHUNK_BYTES = 256
    SMALL_CHUNK_WAIT = 0.0015
    TERMINATE_TIMEOUT = 3
    KILL_TIMEOUT = 5
    THREAD_JOIN_TIMEOUT = 1

    def __init__(self, base_cmd: list[str], cwd: Path, extra_env: dict[str, str]) -> None:
        self.sessions = Path(extra_env["PI_CODING_AGENT_DIR"]).parent / "sessions"
        self._load_assets(Path(base_cmd[0]).parents[1])
        self._event_reader = None
        self._channel: socket.socket | None = None
        self.closed = False
        self.uid = uuid.uuid4().hex[:10]
        self.base_cmd = list(base_cmd)
        self.cwd = cwd
        self.extra_env = dict(extra_env)

        self._comm = None
        self._use_binary = False
        self._bracketed_paste = False
        self._master_fd: int | None = None
        self._proc: subprocess.Popen | None = None
        self._stop_evt = threading.Event()
        self._ack_evt = threading.Event()
        self._reader_thread = None
        self._write_lock = threading.Lock()
        self._submit_lock = threading.Lock()

        self._tx_lock = threading.Lock()
        self._tx_seq = 0
        self._tx_ack = 0
        self._inflight: collections.deque[tuple[int, int]] = collections.deque()
        self._inflight_bytes = 0

        self.stats = {
            "transport": "waiting_for_comm",
            "binary_buffers": False,
            "raw_pty_bytes": 0,
            "tx_frames": 0,
            "tx_wire_bytes": 0,
            "tx_acks": 0,
            "rx_msgs": 0,
            "composer_submits": 0,
            "backpressure_pauses": 0,
            "backpressure_wait_s": 0.0,
            "max_inflight_bytes": 0,
            "last_rtt_ms": None,
            "comm_info": None,
        }

        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        ip = get_ipython()
        if getattr(ip, "kernel", None) is None:
            raise RuntimeError("Не найден IPython kernel для регистрации Jupyter Comm.")
        ip.kernel.comm_manager.register_target(self.TARGET_NAME, self._on_comm_open)

    def _load_assets(self, modules: Path) -> None:
        def asset(name: str) -> str:
            root = (
                modules.parent / "agent/ui/node_modules" if name.startswith("@xterm/") else modules
            )
            text = (root / name).read_text()
            text = re.sub(r"//[#@]\s*sourceMappingURL=.*$", "", text, flags=re.MULTILINE)
            return re.sub(r"</(script|style)", r"<\/\1", text, flags=re.IGNORECASE)

        self.css = asset("@xterm/xterm/css/xterm.css")
        self.js = asset("@xterm/xterm/lib/xterm.js")
        self.fit = asset("@xterm/addon-fit/lib/addon-fit.js")
        self.marked = asset("marked/lib/marked.umd.js")
        # Keep highlighting inside the widget, even when the notebook is offline.
        self.highlight = asset("highlight.js/lib/core.js")
        languages = (
            "python",
            "javascript",
            "typescript",
            "json",
            "bash",
            "sql",
            "css",
            "xml",
            "cpp",
            "java",
        )
        self.grammars = "\n".join(
            f'hljs.registerLanguage("{lang}", library(function(module) {{\n'
            + asset(f"highlight.js/lib/languages/{lang}.js")
            + "\n}));"
            for lang in languages
        )

    def get_stats(self) -> dict:
        with self._tx_lock:
            s = dict(self.stats)
            s["tx_seq"] = self._tx_seq
            s["tx_ack"] = self._tx_ack
            s["inflight_chunks"] = len(self._inflight)
            s["inflight_bytes"] = self._inflight_bytes
            s["bracketed_paste"] = self._bracketed_paste
        raw = s["raw_pty_bytes"]
        s["wire_to_raw_ratio"] = round(s["tx_wire_bytes"] / raw, 2) if raw else 0.0
        return s

    def _comm_send(self, data: dict, buffers: list[bytes] | None = None) -> None:
        comm = self._comm
        if comm is None:
            return

        def _do_send():
            try:
                if buffers:
                    comm.send(data=data, buffers=buffers)
                else:
                    comm.send(data=data)
            except (OSError, RuntimeError, ValueError):
                with self._tx_lock:
                    self.stats["transport"] = "send_failed"
                self._stop_evt.set()
                self._ack_evt.set()

        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(_do_send)
        else:
            _do_send()

    def _write_pty(self, payload: bytes) -> None:
        # Switching sessions can close the PTY while input is waiting to be written.
        with self._write_lock, contextlib.suppress(OSError):
            fd = self._master_fd
            if fd is None:
                return
            remaining = memoryview(payload)
            while remaining and not self._stop_evt.is_set() and self._master_fd == fd:
                try:
                    written = os.write(fd, remaining)
                except BlockingIOError:
                    select.select([], [fd], [], self.IO_RETRY_INTERVAL)
                    continue
                if written <= 0:
                    return
                remaining = remaining[written:]

    def _submit_from_composer(self, text: str) -> None:
        steps = _build_submit_sequence(text, self._bracketed_paste)
        stopped = self._stop_evt

        def _worker():
            with self._submit_lock:
                for payload, delay_s in steps:
                    if stopped.is_set() or self._master_fd is None:
                        return
                    self._write_pty(payload)
                    if stopped.wait(delay_s):
                        return

        threading.Thread(target=_worker, daemon=True).start()

    def _on_comm_open(self, comm, open_msg):
        data = (open_msg.get("content") or {}).get("data") or {}
        if self.closed or data.get("uid") != self.uid:
            return
        self._comm = comm
        self._use_binary = False
        comm.on_msg(lambda msg: self._on_comm_msg(msg) if self._comm is comm else None)
        comm.on_close(lambda msg: self._on_comm_close(msg) if self._comm is comm else None)

        with self._tx_lock:
            self.stats["transport"] = "native_jupyter_comm"
            self.stats["comm_info"] = data.get("info")

        self._comm_send({"t": "bin_probe"}, buffers=[b"PING"])

        cols = int(data.get("cols", DEFAULT_COLS))
        rows = int(data.get("rows", DEFAULT_ROWS))
        self.start_pty(cols=cols, rows=rows, resume=True)

    def _on_comm_close(self, _msg):
        self._comm = None
        self.stop_pty()

    def _send_chat_request(self, kind: str, text: str) -> None:
        channel = self._channel
        if channel is None:
            return
        request = json.dumps({"kind": kind, "text": text}, ensure_ascii=False)
        try:
            channel.sendall((request + "\n").encode())
        except OSError:
            self._comm_send({"t": "chat", "kind": "exit"})

    def _on_comm_msg(self, msg: dict) -> None:
        data = (msg.get("content") or {}).get("data") or {}
        mtype = data.get("t")
        with self._tx_lock:
            self.stats["rx_msgs"] += 1
            if mtype in ("prompt", "submit"):
                self.stats["composer_submits"] += 1

        if mtype == "i":
            text = data.get("d")
            if text:
                self._write_pty(str(text).encode("utf-8"))
        elif mtype in ("prompt", "abort"):
            self._send_chat_request(mtype, str(data.get("d") or ""))
        elif mtype == "submit":
            self._submit_from_composer(str(data.get("d") or ""))
        elif mtype == "a":
            ack_seq = data.get("s")
            if isinstance(ack_seq, int):
                self._handle_tx_ack(ack_seq)
        elif mtype == "r":
            self._set_winsize(data.get("rows", DEFAULT_ROWS), data.get("cols", DEFAULT_COLS))
        elif mtype == "ping":
            self._comm_send({"t": "pong", "ts": data.get("ts")})
        elif mtype == "rtt":
            with self._tx_lock:
                self.stats["last_rtt_ms"] = data.get("ms")
        elif mtype == "bin_ok":
            ok = bool(data.get("ok"))
            with self._tx_lock:
                self._use_binary = ok
                self.stats["binary_buffers"] = ok
        elif mtype == "history":
            self._comm_send({"t": "history", "items": self.history()})
        elif mtype == "open_session":
            key = data.get("key")
            if isinstance(key, str) and any(item["key"] == key for item in self.history()):
                self.start_pty(
                    data.get("cols", DEFAULT_COLS), data.get("rows", DEFAULT_ROWS), session=key
                )
            else:
                self._comm_send({"t": "chat", "kind": "missing"})
        elif mtype in ("new_session", "resume_session"):
            self.start_pty(
                int(data.get("cols", DEFAULT_COLS)),
                int(data.get("rows", DEFAULT_ROWS)),
                resume=mtype == "resume_session",
            )

    def _send_pty_chunk(self, raw_bytes: bytes) -> None:
        if not raw_bytes or self._comm is None:
            return
        self._bracketed_paste = _update_bracketed_paste_state(raw_bytes, self._bracketed_paste)
        n = len(raw_bytes)
        with self._tx_lock:
            self._tx_seq += 1
            seq = self._tx_seq
            use_bin = self._use_binary
            self._inflight.append((seq, n))
            self._inflight_bytes += n
            self.stats["raw_pty_bytes"] += n
            self.stats["tx_frames"] += 1
            self.stats["max_inflight_bytes"] = max(
                self.stats["max_inflight_bytes"], self._inflight_bytes
            )

            if use_bin:
                header = {"t": "o", "s": seq}
                self.stats["tx_wire_bytes"] += n + self.BINARY_HEADER_BYTES
                buffers = [raw_bytes]
            else:
                b64 = base64.b64encode(raw_bytes).decode("ascii")
                header = {"t": "o", "s": seq, "b": b64}
                self.stats["tx_wire_bytes"] += len(b64) + self.BASE64_HEADER_BYTES
                buffers = None

        self._comm_send(header, buffers=buffers)

    def _handle_tx_ack(self, ack_seq: int) -> None:
        with self._tx_lock:
            if ack_seq > self._tx_seq:
                return
            if ack_seq > self._tx_ack:
                self._tx_ack = ack_seq
                self.stats["tx_acks"] += 1
            while self._inflight and self._inflight[0][0] <= self._tx_ack:
                _seq, n = self._inflight.popleft()
                self._inflight_bytes = max(0, self._inflight_bytes - n)
            if (
                self._inflight_bytes <= self.LOW_WATERMARK
                and len(self._inflight) < self.MAX_INFLIGHT_CHUNKS
            ):
                self._ack_evt.set()

    def _need_backpressure(self) -> bool:
        with self._tx_lock:
            return (
                self._inflight_bytes >= self.HIGH_WATERMARK
                or len(self._inflight) >= self.MAX_INFLIGHT_CHUNKS
            )

    def _set_winsize(self, rows: int, cols: int) -> None:
        if self._master_fd is None:
            return
        rows = max(5, min(int(rows), 250))
        cols = max(20, min(int(cols), 500))
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        with contextlib.suppress(OSError):
            fcntl.ioctl(self._master_fd, termios.TIOCSWINSZ, winsize)
            if self._proc and self._proc.poll() is None:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGWINCH)

    def history(self) -> list[dict]:
        items = []
        for path in self.sessions.glob("*.jsonl"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                item = _history_item(path)
            except (OSError, ValueError, AttributeError, TypeError):
                # Pi can still be writing a JSONL record while the history panel opens.
                continue
            if item is not None:
                items.append(item)
        return sorted(items, key=lambda item: item["time"], reverse=True)

    def _events(self, channel: socket.socket, stopped: threading.Event) -> None:
        try:
            with channel.makefile("rb") as stream:
                for line in stream:
                    if stopped.is_set():
                        return
                    event = json.loads(line)
                    self._comm_send({"t": "chat", **event})
        except (OSError, ValueError):
            # The child may stop in the middle of a frame.
            pass
        finally:
            if not stopped.is_set():
                self._comm_send({"t": "chat", "kind": "exit"})

    def start_pty(
        self,
        cols: int = DEFAULT_COLS,
        rows: int = DEFAULT_ROWS,
        resume: bool = False,
        session: str | None = None,
    ) -> None:
        if self.closed:
            return
        self.stop_pty()
        with self._tx_lock:
            self._inflight.clear()
            self._inflight_bytes = 0
            self._tx_ack = self._tx_seq
        self._bracketed_paste = False
        self._ack_evt.set()

        cmd = list(self.base_cmd)
        cmd += ["-e", str(Path(__file__).with_name("chat.ts"))]
        if session:
            cmd += ["--session", str(self.sessions / session)]
        elif resume and any(self.sessions.glob("*.jsonl")):
            cmd.append("--continue")

        self._spawn_pi(cmd)
        self._set_winsize(rows, cols)

        self._stop_evt = threading.Event()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()
        self._event_reader = threading.Thread(
            target=self._events, args=(self._channel, self._stop_evt), daemon=True
        )
        self._event_reader.start()

    def _spawn_pi(self, cmd: list[str]) -> None:
        master_fd, slave_fd = pty.openpty()
        channel, child = socket.socketpair()
        env = {
            "KA_CHAT_FD": str(child.fileno()),
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PI_OFFLINE": "1",
            "PI_SKIP_VERSION_CHECK": "1",
            "PI_TELEMETRY": "0",
            **self.extra_env,
        }

        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=self.cwd,
                env=env,
                start_new_session=True,
                pass_fds=(child.fileno(),),
            )
        except BaseException:
            os.close(master_fd)
            channel.close()
            raise
        finally:
            os.close(slave_fd)
            child.close()
        self._channel = channel
        self._master_fd = master_fd

    def _wait_for_ack(self) -> None:
        started = time.monotonic()
        with self._tx_lock:
            self.stats["backpressure_pauses"] += 1
        self._ack_evt.clear()
        while not self._stop_evt.is_set() and self._need_backpressure():
            self._ack_evt.wait(timeout=self.IO_RETRY_INTERVAL)
        with self._tx_lock:
            self.stats["backpressure_wait_s"] += time.monotonic() - started

    @staticmethod
    def _read_available(fd: int, limit: int, timeout: float) -> bytes | None:
        """None means no data yet. An empty read means EOF."""
        readable, _, _ = select.select([fd], [], [], timeout)
        if not readable:
            return None
        try:
            return os.read(fd, limit)
        except BlockingIOError:
            return None

    def _coalesce(self, fd: int, first: bytes) -> tuple[bytes, bool]:
        # Batch dense output but keep keystroke echoes responsive.
        buf = bytearray(first)
        deadline = time.monotonic() + self.COALESCE_MS
        while len(buf) < self.MAX_CHUNK_BYTES:
            wait = deadline - time.monotonic()
            if wait <= 0:
                break
            if len(buf) < self.SMALL_CHUNK_BYTES:
                wait = min(wait, self.SMALL_CHUNK_WAIT)
            try:
                more = self._read_available(fd, self.MAX_CHUNK_BYTES - len(buf), wait)
            except (OSError, ValueError):
                # If the PTY closes during a burst, still deliver the bytes read so far.
                break
            if more is None:
                break
            if not more:
                return bytes(buf), True
            buf.extend(more)
        return bytes(buf), False

    def _read_loop(self) -> None:
        fd = self._master_fd
        if fd is None:
            return
        os.set_blocking(fd, False)
        while not self._stop_evt.is_set():
            if self._need_backpressure():
                self._wait_for_ack()
                continue
            try:
                first = self._read_available(fd, self.MAX_CHUNK_BYTES, self.READ_TIMEOUT)
            except (OSError, ValueError):
                break
            if first is None:
                continue
            if not first:
                break
            chunk, eof = self._coalesce(fd, first)
            self._send_pty_chunk(chunk)
            if eof:
                break
        self._send_pty_chunk(
            b"\r\n\x1b[33m[Pi exited - start a new chat or open history]\x1b[0m\r\n"
        )

    def close(self) -> None:
        self.closed = True
        self.stop_pty()
        if self._comm:
            comm, self._comm = self._comm, None
            comm.close()

    def stop_pty(self) -> None:
        self._stop_evt.set()
        self._ack_evt.set()
        if self._proc is not None and self._proc.poll() is None:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
                self._proc.wait(timeout=self.TERMINATE_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired):
                with contextlib.suppress(OSError):
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
        if self._master_fd is not None:
            with contextlib.suppress(OSError):
                os.close(self._master_fd)
        if self._proc is not None:
            self._proc.wait(timeout=self.KILL_TIMEOUT)
        if self._reader_thread:
            self._reader_thread.join(timeout=self.THREAD_JOIN_TIMEOUT)
        if self._channel:
            self._channel.close()
            self._channel = None
        if self._event_reader:
            self._event_reader.join(timeout=self.THREAD_JOIN_TIMEOUT)
        self._master_fd = None
        self._proc = None

    def show(self) -> None:
        ui = Path(__file__).with_name("ui")
        markup = (ui / "chat.html").read_text()
        styles = (ui / "chat.css").read_text()
        kernel = (ui / "kernel.js").read_text()
        client = (ui / "chat.js").read_text()
        # Keep CSS inside the widget and load dependencies from the pinned Runtime Store.
        html_doc = f"""
<div id="ka-{self.uid}"></div>
<script>
(() => {{
  const uid = "{self.uid}", targetName = "{self.TARGET_NAME}";
  const contextSize = {CONTEXT};
  const anchor = document.getElementById("ka-" + uid);
  const host = document.createElement("div");
  anchor.append(host);
  const shadow = host.attachShadow({{mode:"open"}});
  shadow.innerHTML = {json.dumps("<style>" + self.css + styles + "</style>" + markup, ensure_ascii=False)};
  function library(factory) {{
    const module = {{exports:{{}}}};
    factory.call(window, module, module.exports, undefined);
    return module.exports;
  }}
  const {{Terminal}} = library(function(module,exports,define) {{
    {self.js}
  }});
  const {{FitAddon}} = library(function(module,exports,define) {{
    {self.fit}
  }});
  const marked = library(function(module,exports,define) {{
    {self.marked}
  }});
  const hljs = library(function(module,exports,window) {{
    {self.highlight}
  }});
  {self.grammars}
  {kernel}
  {client}
}})();
</script>"""
        display(HTML(html_doc))
