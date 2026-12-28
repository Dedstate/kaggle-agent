"""Optional headless smoke. Run PYTHONPATH=. python tests/browser_smoke.py."""

import shutil
import tempfile
import threading
import time
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from test_integration import ROOT, Model, Path, ThreadingHTTPServer, configure
from test_tui import Comm, kernel, tui

s = ThreadingHTTPServer(("127.0.0.1", 0), Model)
s.requests = []
s.script = [("write", {"path": "answer.py", "content": "print(346)\n"})]
threading.Thread(target=s.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    cfg = configure(ROOT, Path(d), s.server_port, shake=True)
    with patch.object(tui, "get_ipython", kernel), patch.object(tui, "display") as display:
        term = tui.KaggleCommTerminalV3(*cfg)
        term.show()
        html = display.call_args.args[0].data
    b = pw.chromium.launch(executable_path=shutil.which("chromium"))
    page = b.new_page()
    page.on("pageerror", lambda e: print("ERROR", e))
    page.evaluate("""() => {
 window.messages = [];
 window.comm = {send(d){messages.push(d)}, open(info){messages.push({t:'open',info})}};
 window.jupyterapp = {shell:{currentWidget:{sessionContext:{session:{kernel:{createComm:()=>comm}}}}}}}""")
    page.set_content(html)
    comm = Comm()
    idx = 0

    def pump(secs):
        global idx
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline:
            for msg in page.evaluate("messages.splice(0)"):
                if msg["t"] == "open":
                    term._on_comm_open(comm, {"content": {"data": msg["info"]}})
                else:
                    comm.receive({"content": {"data": msg}})
            while idx < len(comm.frames):
                data, buff = comm.frames[idx]
                idx += 1
                page.evaluate(
                    "([data,buf])=>comm.onMsg({content:{data},buffers:buf?[new Uint8Array(buf)]:[]})",
                    [data, list(buff[0]) if buff else None],
                )
            page.wait_for_timeout(30)

    try:
        pump(3)
        assert not s.requests, "Unexpected background model call"
        page.locator("textarea[id^=kt-input]").fill("Проверка")
        page.keyboard.press("Enter")
        pump(4)
        print("requests", len(s.requests), term.get_stats())
        assert "DONE" in page.locator("body").inner_text()
        assert len(s.requests) == 2 and "Проверка" in str(s.requests[0]["messages"])
        assert "Python compilation passed" in str(s.requests[-1]["messages"])
        assert (cfg[1] / "answer.py").read_text() == "print(346)\n"
        assert term.get_stats()["binary_buffers"] and term.get_stats()["tx_acks"]
    finally:
        term.close()
        b.close()
        s.shutdown()
        s.server_close()
