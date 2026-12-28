"""Chat and terminal views of one Pi session over Jupyter Comm."""

import asyncio
import base64
import collections
import fcntl
import json
import os
import pathlib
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

from IPython import get_ipython
from IPython.display import HTML, display


def _update_bracketed_paste_state(chunk: bytes, current: bool) -> bool:
    idx_on = chunk.rfind(b"\x1b[?2004h")
    idx_off = chunk.rfind(b"\x1b[?2004l")
    if idx_on == -1 and idx_off == -1:
        return current
    return idx_on > idx_off


def _build_submit_sequence(text: str, bracketed_paste: bool):
    """Формирует шаги (payload_bytes, pause_after_s) для чистой отправки промпта из локальной строки ввода."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized:
        return [(b"\r", 0.0)]
    if "\n" in normalized:
        if bracketed_paste:
            body = b"\x1b[200~" + normalized.encode("utf-8") + b"\x1b[201~"
            return [(body, 0.06), (b"\r", 0.0)]
        return [(normalized.replace("\n", "\r").encode("utf-8"), 0.04), (b"\r", 0.0)]
    return [(normalized.encode("utf-8"), 0.035), (b"\r", 0.0)]


class KaggleCommTerminalV3:
    TARGET_NAME = "kaggle_pi_tui_comm_v3"
    COALESCE_MS = 0.016  # 16 ms батчинг при плотном потоке
    MAX_CHUNK_BYTES = 16384  # Максимум 16 KiB в одном бинарном фрейме
    HIGH_WATERMARK = 65536  # Пауза чтения PTY при >= 64 KiB в полёте
    LOW_WATERMARK = 16384  # Снятие паузы при <= 16 KiB
    MAX_INFLIGHT_CHUNKS = 8  # Максимум 8 неподтверждённых фреймов

    def __init__(self, base_cmd, cwd, extra_env):
        self.sessions = pathlib.Path(extra_env["PI_CODING_AGENT_DIR"]).parent / "sessions"
        modules = pathlib.Path(base_cmd[0]).parents[1]

        def asset(name):
            text = (modules / name).read_text()
            text = re.sub(r"//[#@]\s*sourceMappingURL=.*$", "", text, flags=re.MULTILINE)
            return re.sub(r"</(script|style)", r"<\/\1", text, flags=re.IGNORECASE)

        self.css = asset("@xterm/xterm/css/xterm.css")
        self.js = asset("@xterm/xterm/lib/xterm.js")
        self.fit = asset("@xterm/addon-fit/lib/addon-fit.js")
        self.marked = asset("marked/lib/marked.umd.js")
        # These CommonJS modules ship with the locked Pi runtime. Do not initialize
        # highlight.js on the surrounding notebook or fetch grammars from a CDN.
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
        self._event_reader = None
        self._channel = None
        self.closed = False
        self.uid = uuid.uuid4().hex[:10]
        self.base_cmd = list(base_cmd)
        self.cwd = cwd
        self.extra_env = dict(extra_env or {})

        self._comm = None
        self._use_binary = False
        self._bracketed_paste = False
        self._master_fd = None
        self._proc = None
        self._stop_evt = threading.Event()
        self._ack_evt = threading.Event()
        self._reader_thread = None
        self._write_lock = threading.Lock()
        self._submit_lock = threading.Lock()

        self._tx_lock = threading.Lock()
        self._tx_seq = 0
        self._tx_ack = 0
        self._inflight = collections.deque()  # (seq, nbytes)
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
        if ip is None or not hasattr(ip, "kernel") or ip.kernel is None:
            raise RuntimeError("Не найден IPython kernel для регистрации Jupyter Comm.")
        ip.kernel.comm_manager.register_target(self.TARGET_NAME, self._on_comm_open)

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

    def _comm_send(self, data: dict, buffers=None):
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

    def _write_pty(self, payload: bytes):
        with self._write_lock:
            fd = self._master_fd
            if fd is None or not payload:
                return
            try:
                view = memoryview(payload)
                written = 0
                while written < len(view):
                    if self._stop_evt.is_set() or self._master_fd != fd:
                        return
                    try:
                        n = os.write(fd, view[written:])
                    except BlockingIOError:
                        select.select([], [fd], [], 0.1)
                        continue
                    if n <= 0:
                        break
                    written += n
            except OSError:
                pass

    def _submit_from_composer(self, text: str):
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

        cols = int(data.get("cols", 100))
        rows = int(data.get("rows", 30))
        has_history = bool(list(self.sessions.glob("*.jsonl")))
        self.start_pty(cols=cols, rows=rows, resume=has_history)

    def _on_comm_close(self, _msg):
        self._comm = None
        self.stop_pty()

    def _on_comm_msg(self, msg):
        data = (msg.get("content") or {}).get("data") or {}
        mtype = data.get("t")
        with self._tx_lock:
            self.stats["rx_msgs"] += 1

        if mtype == "i":
            text = data.get("d")
            if text:
                self._write_pty(str(text).encode("utf-8"))
        elif mtype in ("prompt", "abort"):
            if mtype == "prompt":
                with self._tx_lock:
                    self.stats["composer_submits"] += 1
            if self._channel is not None:
                request = {"kind": mtype, "text": str(data.get("d") or "")}
                try:
                    self._channel.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode())
                except OSError:
                    self._comm_send({"t": "chat", "kind": "exit"})
        elif mtype == "submit":
            text = str(data.get("d") or "")
            with self._tx_lock:
                self.stats["composer_submits"] += 1
            self._submit_from_composer(text)
        elif mtype == "a":
            ack_seq = data.get("s")
            if isinstance(ack_seq, int):
                self._handle_tx_ack(ack_seq)
        elif mtype == "r":
            self._set_winsize(data.get("rows", 30), data.get("cols", 100))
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
                self.start_pty(data.get("cols", 100), data.get("rows", 30), session=key)
            else:
                self._comm_send({"t": "chat", "kind": "missing"})
        elif mtype == "new_session":
            self.start_pty(int(data.get("cols", 100)), int(data.get("rows", 30)), resume=False)
        elif mtype == "resume_session":
            self.start_pty(int(data.get("cols", 100)), int(data.get("rows", 30)), resume=True)

    def _send_pty_chunk(self, raw_bytes: bytes):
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
                self.stats["tx_wire_bytes"] += n + 20
                buffers = [raw_bytes]
            else:
                b64 = base64.b64encode(raw_bytes).decode("ascii")
                header = {"t": "o", "s": seq, "b": b64}
                self.stats["tx_wire_bytes"] += len(b64) + 24
                buffers = None

        self._comm_send(header, buffers=buffers)

    def _handle_tx_ack(self, ack_seq: int):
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

    def _set_winsize(self, rows: int, cols: int):
        if self._master_fd is None:
            return
        rows = max(5, min(int(rows), 250))
        cols = max(20, min(int(cols), 500))
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        try:
            fcntl.ioctl(self._master_fd, termios.TIOCSWINSZ, winsize)
            if self._proc and self._proc.poll() is None:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGWINCH)
        except OSError:
            pass

    def history(self):
        items = []
        for path in self.sessions.glob("*.jsonl"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                with path.open() as stream:
                    header = json.loads(stream.readline())
                    if header.get("type") != "session":
                        continue
                    for line in stream:
                        message = json.loads(line).get("message", {})
                        if message.get("role") != "user":
                            continue
                        text = message.get("content", "")
                        if isinstance(text, list):
                            text = " ".join(
                                c.get("text", "") for c in text if c.get("type") == "text"
                            )
                        items.append(
                            {
                                "title": " ".join(text.split())[:100],
                                "key": path.name,
                                "id": header.get("id"),
                                "time": int(path.stat().st_mtime * 1000),
                            }
                        )
                        break
            except (OSError, ValueError, AttributeError, TypeError):
                continue
        return sorted(items, key=lambda i: i["time"], reverse=True)

    def _events(self, channel, stopped):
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

    def start_pty(self, cols=100, rows=30, resume=False, session=None):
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
        cmd += ["-e", str(pathlib.Path(__file__).with_name("chat.ts"))]
        if session:
            cmd += ["--session", str(self.sessions / session)]
        elif resume and list(self.sessions.glob("*.jsonl")):
            cmd.append("--continue")

        master_fd, slave_fd = pty.openpty()
        channel, child = socket.socketpair()
        env = {"KA_CHAT_FD": str(child.fileno())}
        env.update(
            {
                "TERM": "xterm-256color",
                "COLORTERM": "truecolor",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PI_OFFLINE": "1",
                "PI_SKIP_VERSION_CHECK": "1",
                "PI_TELEMETRY": "0",
            }
        )
        env.update(self.extra_env)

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
        self._set_winsize(rows, cols)

        self._stop_evt = threading.Event()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()
        self._event_reader = threading.Thread(
            target=self._events, args=(channel, self._stop_evt), daemon=True
        )
        self._event_reader.start()

    def _read_loop(self):
        fd = self._master_fd
        os.set_blocking(fd, False)
        buf = bytearray()

        while not self._stop_evt.is_set() and fd is not None:
            if self._need_backpressure():
                t_bp = time.monotonic()
                with self._tx_lock:
                    self.stats["backpressure_pauses"] += 1
                self._ack_evt.clear()
                while not self._stop_evt.is_set() and self._need_backpressure():
                    self._ack_evt.wait(timeout=0.1)
                with self._tx_lock:
                    self.stats["backpressure_wait_s"] += time.monotonic() - t_bp
                continue

            try:
                rlist, _, _ = select.select([fd], [], [], 0.05)
            except (OSError, ValueError):
                break
            if not rlist:
                continue

            try:
                chunk = os.read(fd, self.MAX_CHUNK_BYTES)
                if chunk == b"":
                    break
                buf.extend(chunk)
            except BlockingIOError:
                continue
            except OSError:
                break

            t_start = time.monotonic()
            while len(buf) < self.MAX_CHUNK_BYTES:
                rem = self.COALESCE_MS - (time.monotonic() - t_start)
                if rem <= 0:
                    break
                wait_s = min(rem, 0.0015) if len(buf) < 256 else rem
                try:
                    r2, _, _ = select.select([fd], [], [], wait_s)
                except (OSError, ValueError):
                    break
                if not r2:
                    break
                try:
                    more = os.read(fd, self.MAX_CHUNK_BYTES - len(buf))
                    if more == b"":
                        self._send_pty_chunk(bytes(buf))
                        buf.clear()
                        self._send_pty_chunk(
                            b"\r\n\x1b[33m[Pi exited - start a new chat or open history]\x1b[0m\r\n"
                        )
                        return
                    buf.extend(more)
                except BlockingIOError:
                    break
                except OSError:
                    break

            if buf:
                self._send_pty_chunk(bytes(buf))
                buf.clear()

        if buf:
            self._send_pty_chunk(bytes(buf))
        self._send_pty_chunk(
            b"\r\n\x1b[33m[Pi exited - start a new chat or open history]\x1b[0m\r\n"
        )

    def close(self):
        self.closed = True
        self.stop_pty()
        if self._comm:
            comm, self._comm = self._comm, None
            comm.close()

    def stop_pty(self):
        self._stop_evt.set()
        self._ack_evt.set()
        if self._proc is not None and self._proc.poll() is None:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
                self._proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
                except OSError:
                    pass
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
        if self._proc is not None:
            self._proc.wait(timeout=5)
        if self._reader_thread:
            self._reader_thread.join(timeout=1)
        if self._channel:
            self._channel.close()
            self._channel = None
        if self._event_reader:
            self._event_reader.join(timeout=1)
        self._master_fd = None
        self._proc = None

    def show(self):
        ui = pathlib.Path(__file__).with_name("ui")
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
  const contextSize = {int(self.extra_env.get("KA_CONTEXT", 16384))};
  const mode = {json.dumps(self.extra_env.get("KA_MODE"))}, shake = {json.dumps(any("pi-shake" in a for a in self.base_cmd))};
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
