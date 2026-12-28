"""Binary Comm v3 from 06_tui_workbench, with local assets and isolated Pi environment."""

import asyncio
import base64
import collections
import fcntl
import os
import pathlib
import pty
import re
import select
import signal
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
            text = (modules / "@xterm" / name).read_text()
            text = re.sub(r"//[#@]\s*sourceMappingURL=.*$", "", text, flags=re.MULTILINE)
            return re.sub(r"</(script|style)", r"<\/\1", text, flags=re.IGNORECASE)

        self.css = asset("xterm/css/xterm.css")
        self.js = asset("xterm/lib/xterm.js")
        self.fit = asset("addon-fit/lib/addon-fit.js")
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

    def start_pty(self, cols=100, rows=30, resume=False):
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
        if resume and list(self.sessions.glob("*.jsonl")):
            cmd.append("--continue")

        master_fd, slave_fd = pty.openpty()
        env = {"KA_COMPOSER": "1"}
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
                close_fds=True,
            )
        except BaseException:
            os.close(master_fd)
            raise
        finally:
            os.close(slave_fd)
        self._master_fd = master_fd
        self._set_winsize(rows, cols)

        self._stop_evt = threading.Event()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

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
                            b"\r\n\x1b[33m[Pi exited - click New or Resume]\x1b[0m\r\n"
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
        self._send_pty_chunk(b"\r\n\x1b[33m[Pi exited - click New or Resume]\x1b[0m\r\n")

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
        self._master_fd = None
        self._proc = None

    def show(self):
        uid = self.uid
        target = self.TARGET_NAME
        html_doc = f"""
<style>
{self.css}
#kt-root-{uid} {{
  display: flex;
  flex-direction: column;
  height: 78vh;
  min-height: 500px;
  background: #0d1117;
  border: 1px solid #30363d;
  border-radius: 10px;
  overflow: hidden;
  font-family: system-ui, -apple-system, sans-serif;
  box-shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
  box-sizing: border-box;
}}
#kt-root-{uid}.kt-portal-fs {{
  position: fixed !important;
  inset: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  max-width: none !important;
  max-height: none !important;
  margin: 0 !important;
  border-radius: 0 !important;
  border: none !important;
  z-index: 2147483647 !important;
}}
#kt-root-{uid} .kt-bar {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 12px;
  background: #161b22;
  border-bottom: 1px solid #21262d;
  color: #c9d1d9;
  font-size: 12.5px;
  user-select: none;
  flex-shrink: 0;
  gap: 8px;
}}
#kt-root-{uid} .kt-title {{
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  min-width: 0;
}}
#kt-root-{uid} .kt-dot {{
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #7aa2f7;
  box-shadow: 0 0 8px rgba(122, 162, 247, 0.7);
  flex-shrink: 0;
}}
#kt-root-{uid} .kt-meta {{
  color: #8b949e;
  font-weight: 400;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}}
#kt-root-{uid} .kt-actions {{
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}}
#kt-root-{uid} .kt-btn {{
  background: #21262d;
  color: #c9d1d9;
  border: 1px solid #30363d;
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 12px;
  cursor: pointer;
  transition: background 0.12s ease, border-color 0.12s ease;
}}
#kt-root-{uid} .kt-btn:hover {{ background: #30363d; }}
#kt-root-{uid} .kt-btn.kt-active {{
  background: #1c2d42;
  border-color: #388bfd;
  color: #79c0ff;
}}
#kt-root-{uid} .kt-btn.kt-primary {{
  background: #1f6feb;
  border-color: #388bfd;
  color: #ffffff;
}}
#kt-root-{uid} .kt-btn.kt-primary:hover {{ background: #388bfd; }}
#kt-root-{uid} .kt-stage {{
  flex: 1;
  padding: 8px 10px 4px 10px;
  min-height: 0;
  background: #0d1117;
}}
/* --- Гармоничная локальная строка ввода (0 ms) в стиле Warp / OpenCode --- */
#kt-root-{uid} .kt-composer {{
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 9px 12px 10px 14px;
  background: #0f141b;
  border-top: 1px solid #21262d;
  flex-shrink: 0;
  transition: border-color 0.15s ease, background 0.15s ease;
}}
#kt-root-{uid} .kt-composer:focus-within {{
  background: #111822;
  border-top-color: #388bfd;
}}
#kt-root-{uid} .kt-composer.kt-hidden {{
  display: none;
}}
#kt-root-{uid} .kt-prompt-icon {{
  color: #7aa2f7;
  font-family: "JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 14px;
  font-weight: 700;
  line-height: 22px;
  user-select: none;
  flex-shrink: 0;
}}
#kt-root-{uid} .kt-input {{
  flex: 1;
  background: transparent;
  border: none;
  outline: none;
  resize: none;
  color: #e6edf3;
  font-family: "JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 13.5px;
  line-height: 22px;
  min-height: 22px;
  max-height: 154px;
  padding: 0;
  margin: 0;
  overflow-y: auto;
  box-sizing: border-box;
}}
#kt-root-{uid} .kt-input::placeholder {{
  color: #545d68;
}}
#kt-root-{uid} .kt-composer-right {{
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  padding-bottom: 1px;
}}
#kt-root-{uid} .kt-hint {{
  color: #6e7681;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  user-select: none;
  white-space: nowrap;
}}
#kt-root-{uid} .kt-send {{
  background: #238636;
  border: 1px solid #2ea043;
  color: #ffffff;
  border-radius: 6px;
  padding: 3px 10px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  line-height: 18px;
}}
#kt-root-{uid} .kt-send:hover {{
  background: #2ea043;
}}
</style>

<div id="kt-anchor-{uid}">
  <div id="kt-root-{uid}">
    <div class="kt-bar">
      <div class="kt-title">
        <span class="kt-dot" id="kt-dot-{uid}"></span>
        <span>Pi TUI · Muse Glimmer</span>
        <span class="kt-meta" id="kt-meta-{uid}">connecting to kernel comm...</span>
      </div>
      <div class="kt-actions">
        <button class="kt-btn kt-active" data-act="toggle_input" id="kt-inbtn-{uid}" title="Toggle 0ms local input bar (Alt+I)">Input</button>
        <button class="kt-btn" data-act="esc" title="Interrupt generation (Esc)">Esc</button>
        <button class="kt-btn" data-act="ctrlc" title="Send Ctrl+C">Ctrl+C</button>
        <button class="kt-btn" data-act="resume" title="Resume last Pi session">Resume</button>
        <button class="kt-btn" data-act="new" title="Start new Pi session">New</button>
        <button class="kt-btn kt-primary" data-act="fs" id="kt-fsbtn-{uid}">Expand</button>
      </div>
    </div>
    <div class="kt-stage" id="kt-stage-{uid}"></div>
    <div class="kt-composer" id="kt-composer-{uid}">
      <span class="kt-prompt-icon">❯</span>
      <textarea
        class="kt-input"
        id="kt-input-{uid}"
        rows="1"
        spellcheck="false"
        autocomplete="off"
        placeholder="Напишите промпт или /команду (0 ms локально · Enter — отправить, Shift+Enter — новая строка)..."
      ></textarea>
      <div class="kt-composer-right">
        <span class="kt-hint">Enter ↵ · ↑↓</span>
        <button class="kt-send" id="kt-send-{uid}" title="Send to Pi (Enter)">Send</button>
      </div>
    </div>
  </div>
</div>

<script>
(function() {{
  if (typeof window.__KT_V3_CLEANUP__ === "function") {{
    try {{ window.__KT_V3_CLEANUP__(); }} catch (_) {{}}
  }}

  const uid = "{uid}";
  const targetName = "{target}";
  const anchor = document.getElementById("kt-anchor-" + uid);
  const root = document.getElementById("kt-root-" + uid);
  const stage = document.getElementById("kt-stage-" + uid);
  const meta = document.getElementById("kt-meta-" + uid);
  const dot = document.getElementById("kt-dot-" + uid);
  const fsBtn = document.getElementById("kt-fsbtn-" + uid);
  const inBtn = document.getElementById("kt-inbtn-" + uid);
  const composer = document.getElementById("kt-composer-" + uid);
  const inputEl = document.getElementById("kt-input-" + uid);
  const sendBtn = document.getElementById("kt-send-" + uid);
  if (!anchor || !root || !stage || !inputEl) return;

  if (!window.__KT_XTERM_LOADED__) {{
    const xMod = {{ exports: {{}} }};
    (function(module, exports, define) {{
      {self.js}
    }}).call(window, xMod, xMod.exports, undefined);

    const fMod = {{ exports: {{}} }};
    (function(module, exports, define) {{
      {self.fit}
    }}).call(window, fMod, fMod.exports, undefined);

    window.__KT_XTERM__ = xMod.exports.Terminal || window.Terminal;
    window.__KT_FIT__ = fMod.exports.FitAddon || (window.FitAddon && window.FitAddon.FitAddon);
    window.__KT_XTERM_LOADED__ = true;
  }}

  const Terminal = window.__KT_XTERM__;
  const FitAddon = window.__KT_FIT__;
  if (!Terminal || !FitAddon) {{
    meta.textContent = "ERROR: xterm.js failed";
    return;
  }}

  const term = new Terminal({{
    cursorBlink: true,
    cursorStyle: "bar",
    fontSize: 13.5,
    lineHeight: 1.25,
    fontFamily: '"JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
    scrollback: 5000,
    theme: {{
      background: "#0d1117",
      foreground: "#e6edf3",
      cursor: "#7aa2f7",
      selectionBackground: "#264f78",
      black: "#15161e",
      red: "#f7768e",
      green: "#9ece6a",
      yellow: "#e0af68",
      blue: "#7aa2f7",
      magenta: "#bb9af7",
      cyan: "#7dcfff",
      white: "#a9b1d6",
      brightBlack: "#414868",
      brightRed: "#f7768e",
      brightGreen: "#9ece6a",
      brightYellow: "#e0af68",
      brightBlue: "#7aa2f7",
      brightMagenta: "#bb9af7",
      brightCyan: "#7dcfff",
      brightWhite: "#c0caf5",
    }},
  }});

  const fitAddon = new FitAddon();
  term.loadAddon(fitAddon);
  term.open(stage);

  const stopBubble = (e) => e.stopPropagation();
  root.addEventListener("keydown", stopBubble, false);
  root.addEventListener("keyup", stopBubble, false);
  root.addEventListener("keypress", stopBubble, false);
  const onStageMouseDown = () => term.focus();
  stage.addEventListener("mousedown", onStageMouseDown);

  function findLiveKernel() {{
    const app = window.jupyterapp;
    const classic = window.Jupyter?.notebook?.kernel?.comm_manager;
    if (!app && classic?.new_comm) {{
      return {{ via: "classic", kernel: {{ createComm(target) {{
        let channel;
        return {{
          open(info) {{
            channel = classic.new_comm(target, info);
            channel.on_msg(msg => this.onMsg(msg));
          }},
          send(data) {{ channel.send(data); }},
          close() {{ channel?.close(); }}
        }};
      }} }} }};
    }}
    if (!app) return {{ kernel: null, via: "no_jupyterapp" }};
    try {{
      const cur = app.shell && app.shell.currentWidget;
      const k1 = cur && cur.sessionContext && cur.sessionContext.session && cur.sessionContext.session.kernel;
      if (k1 && typeof k1.createComm === "function") {{
        return {{ kernel: k1, via: "shell.currentWidget" }};
      }}
    }} catch (_) {{}}
    try {{
      if (app.shell && typeof app.shell.widgets === "function") {{
        const iter = app.shell.widgets("main");
        if (iter) {{
          if (typeof iter[Symbol.iterator] === "function") {{
            for (const w of iter) {{
              const k = w && w.sessionContext && w.sessionContext.session && w.sessionContext.session.kernel;
              if (k && typeof k.createComm === "function") {{
                return {{ kernel: k, via: "shell.widgets(for-of)" }};
              }}
            }}
          }} else if (typeof iter.next === "function") {{
            let w;
            while ((w = iter.next())) {{
              const k = w && w.sessionContext && w.sessionContext.session && w.sessionContext.session.kernel;
              if (k && typeof k.createComm === "function") {{
                return {{ kernel: k, via: "shell.widgets(lumino)" }};
              }}
            }}
          }}
        }}
      }}
    }} catch (_) {{}}
    return {{ kernel: null, via: "not_found_in_jupyterapp" }};
  }}

  let comm = null;
  let destroyed = false;
  let isExpanded = false;
  let modeTag = "";
  let rttTag = "";
  let binTag = "";
  let lastAcked = 0;
  let ackPendingSeq = 0;
  let ackTimer = null;
  let resizeTimer = null;

  // Локальная история строки ввода (0 ms)
  const history = [];
  let histIdx = -1;
  let draftBeforeHist = "";

  function updateMeta() {{
    const parts = [`${{term.cols}}x${{term.rows}}`];
    if (binTag) parts.push(binTag);
    if (rttTag) parts.push(rttTag);
    if (modeTag) parts.push(modeTag);
    meta.textContent = parts.join(" · ");
  }}

  function autoResizeInput() {{
    inputEl.style.height = "22px";
    const nextH = Math.min(inputEl.scrollHeight, 154);
    inputEl.style.height = nextH + "px";
  }}

  function submitComposer() {{
    if (destroyed || !comm) return;
    const raw = inputEl.value;
    const trimmed = raw.trim();
    if (trimmed) {{
      if (history.length === 0 || history[history.length - 1] !== raw) {{
        history.push(raw);
        if (history.length > 100) history.shift();
      }}
    }}
    histIdx = -1;
    draftBeforeHist = "";
    comm.send({{ t: "submit", d: raw }});
    inputEl.value = "";
    autoResizeInput();
    inputEl.focus();
  }}

  inputEl.addEventListener("input", () => {{
    autoResizeInput();
    if (histIdx !== -1) histIdx = -1;
  }});

  inputEl.addEventListener("keydown", (e) => {{
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {{
      e.preventDefault();
      submitComposer();
      return;
    }}
    if (e.key === "Escape") {{
      if (!inputEl.value) {{
        e.preventDefault();
        if (comm) comm.send({{ t: "i", d: "\\x1b" }});
      }}
      return;
    }}
    if (e.key === "c" && e.ctrlKey && !e.metaKey && !e.altKey) {{
      const hasSel = inputEl.selectionStart !== inputEl.selectionEnd;
      if (!hasSel && comm) {{
        e.preventDefault();
        comm.send({{ t: "i", d: "\\x03" }});
      }}
      return;
    }}
    if (e.key === "ArrowUp" && !e.shiftKey && !e.altKey && !e.ctrlKey) {{
      const beforeCursor = inputEl.value.slice(0, inputEl.selectionStart);
      if (!beforeCursor.includes("\\n") && history.length > 0) {{
        e.preventDefault();
        if (histIdx === -1) {{
          draftBeforeHist = inputEl.value;
          histIdx = history.length - 1;
        }} else if (histIdx > 0) {{
          histIdx -= 1;
        }}
        inputEl.value = history[histIdx];
        autoResizeInput();
        inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length);
      }}
      return;
    }}
    if (e.key === "ArrowDown" && !e.shiftKey && !e.altKey && !e.ctrlKey && histIdx !== -1) {{
      const afterCursor = inputEl.value.slice(inputEl.selectionEnd);
      if (!afterCursor.includes("\\n")) {{
        e.preventDefault();
        if (histIdx < history.length - 1) {{
          histIdx += 1;
          inputEl.value = history[histIdx];
        }} else {{
          histIdx = -1;
          inputEl.value = draftBeforeHist;
        }}
        autoResizeInput();
        inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length);
      }}
      return;
    }}
  }});

  sendBtn.addEventListener("click", () => submitComposer());

  // Alt+I переключает фокус в локальную строку ввода из любого места виджета
  const onRootHotkey = (e) => {{
    if (e.altKey && (e.key === "i" || e.key === "I")) {{
      e.preventDefault();
      if (composer.classList.contains("kt-hidden")) {{
        composer.classList.remove("kt-hidden");
        inBtn.classList.add("kt-active");
        setTimeout(() => syncSize(), 30);
      }}
      inputEl.focus();
    }}
  }};
  root.addEventListener("keydown", onRootHotkey, true);

  function b64ToBytes(b64) {{
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return arr;
  }}

  function toUint8(buf) {{
    if (buf instanceof Uint8Array) return buf;
    if (buf instanceof ArrayBuffer) return new Uint8Array(buf);
    if (ArrayBuffer.isView(buf)) return new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength);
    return null;
  }}

  function scheduleAck(seq) {{
    if (seq > ackPendingSeq) ackPendingSeq = seq;
    if (!ackTimer && ackPendingSeq > lastAcked) {{
      ackTimer = setTimeout(() => {{
        ackTimer = null;
        if (!destroyed && comm && ackPendingSeq > lastAcked) {{
          lastAcked = ackPendingSeq;
          comm.send({{ t: "a", s: lastAcked }});
        }}
      }}, 16);
    }}
  }}

  term.onData((data) => {{
    if (!destroyed && comm && data) {{
      comm.send({{ t: "i", d: data }});
    }}
  }});

  const onStagePaste = (e) => {{
    const text = (e.clipboardData || window.clipboardData)?.getData("text");
    if (text && comm) {{
      e.preventDefault();
      e.stopPropagation();
      comm.send({{ t: "i", d: text.replace(/\\r?\\n/g, "\\r") }});
    }}
  }};
  stage.addEventListener("paste", onStagePaste, true);

  const syncSize = () => {{
    if (destroyed) return;
    try {{
      fitAddon.fit();
      updateMeta();
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {{
        resizeTimer = null;
        if (comm) comm.send({{ t: "r", cols: term.cols, rows: term.rows }});
      }}, 40);
    }} catch (_) {{}}
  }};

  function enterPortalExpand() {{
    document.body.appendChild(root);
    root.classList.add("kt-portal-fs");
    isExpanded = true;
    modeTag = "overlay";
    fsBtn.textContent = "Collapse";
    setTimeout(() => {{
      syncSize();
      if (!composer.classList.contains("kt-hidden")) inputEl.focus();
      else term.focus();
    }}, 50);
  }}

  function exitPortalExpand() {{
    root.classList.remove("kt-portal-fs");
    if (anchor.isConnected) anchor.appendChild(root);
    isExpanded = false;
    modeTag = "";
    fsBtn.textContent = "Expand";
    setTimeout(() => {{ syncSize(); }}, 50);
  }}

  root.querySelectorAll(".kt-btn").forEach((btn) => {{
    btn.addEventListener("click", () => {{
      const act = btn.dataset.act;
      if (act === "fs") {{
        if (isExpanded) exitPortalExpand();
        else enterPortalExpand();
        return;
      }}
      if (act === "toggle_input") {{
        const hidden = composer.classList.toggle("kt-hidden");
        inBtn.classList.toggle("kt-active", !hidden);
        setTimeout(() => {{
          syncSize();
          if (hidden) term.focus();
          else inputEl.focus();
        }}, 30);
        return;
      }}
      if (!comm) return;
      if (act === "ctrlc") {{
        comm.send({{ t: "i", d: "\\x03" }});
      }} else if (act === "esc") {{
        comm.send({{ t: "i", d: "\\x1b" }});
      }} else if (act === "new") {{
        term.reset();
        comm.send({{ t: "new_session", cols: term.cols, rows: term.rows }});
      }} else if (act === "resume") {{
        term.reset();
        comm.send({{ t: "resume_session", cols: term.cols, rows: term.rows }});
      }}
      if (!composer.classList.contains("kt-hidden")) inputEl.focus();
      else term.focus();
    }});
  }});

  const ro = new ResizeObserver(() => syncSize());
  ro.observe(stage);

  fitAddon.fit();
  const found = findLiveKernel();
  if (!found.kernel) {{
    dot.style.background = "#f7768e";
    meta.textContent = `Comm unavailable (${{found.via}})`;
    return;
  }}

  try {{
    comm = found.kernel.createComm(targetName);
    comm.onMsg = (msg) => {{
      if (destroyed) return;
      const d = (msg && msg.content && msg.content.data) || {{}};
      if (d.t === "o") {{
        const seq = d.s || 0;
        let bytes = null;
        if (msg.buffers && msg.buffers.length > 0) {{
          bytes = toUint8(msg.buffers[0]);
        }} else if (d.b) {{
          bytes = b64ToBytes(d.b);
        }}
        if (bytes) {{
          term.write(bytes, () => scheduleAck(seq));
        }}
      }} else if (d.t === "bin_probe") {{
        const ok = Boolean(msg.buffers && msg.buffers.length > 0 && toUint8(msg.buffers[0])?.byteLength === 4);
        binTag = ok ? "binary" : "b64";
        comm.send({{ t: "bin_ok", ok }});
        comm.send({{ t: "ping", ts: performance.now() }});
        updateMeta();
      }} else if (d.t === "pong") {{
        const rtt = Math.round(performance.now() - Number(d.ts || 0));
        rttTag = `${{rtt}}ms`;
        comm.send({{ t: "rtt", ms: rtt }});
        updateMeta();
      }}
    }};

    comm.open({{
      uid: uid,
      cols: term.cols,
      rows: term.rows,
      info: {{ via: found.via, kernel_name: found.kernel.name || "" }},
    }});
    dot.style.background = "#9ece6a";
    dot.style.boxShadow = "0 0 8px rgba(158, 206, 106, 0.7)";
    updateMeta();
    inputEl.focus();
  }} catch (err) {{
    dot.style.background = "#f7768e";
    meta.textContent = "Comm error: " + String(err);
  }}

  window.__KT_V3_CLEANUP__ = () => {{
    destroyed = true;
    if (ackTimer) clearTimeout(ackTimer);
    if (resizeTimer) clearTimeout(resizeTimer);
    ro.disconnect();
    root.removeEventListener("keydown", stopBubble, false);
    root.removeEventListener("keyup", stopBubble, false);
    root.removeEventListener("keypress", stopBubble, false);
    root.removeEventListener("keydown", onRootHotkey, true);
    stage.removeEventListener("mousedown", onStageMouseDown);
    stage.removeEventListener("paste", onStagePaste, true);
    try {{ if (comm) comm.close(); }} catch (_) {{}}
    try {{ term.dispose(); }} catch (_) {{}}
    if (root.parentNode === document.body) root.remove();
  }};
}})();
</script>
"""
        display(HTML(html_doc))
