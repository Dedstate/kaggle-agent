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
s.answer = "Получается **346**. Сохранил результат в `answer.py`.\n\n```python\nprint(346)\n```"
s.script = [("write", {"path": "answer.py", "content": "print(346)\n"})]
threading.Thread(target=s.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
    cfg = configure(ROOT, Path(d), s.server_port)
    with patch.object(tui, "get_ipython", kernel), patch.object(tui, "display") as display:
        term = tui.KaggleCommTerminalV3(*cfg)
        term.show()
        html = display.call_args.args[0].data
    b = pw.chromium.launch(executable_path=shutil.which("chromium"))
    page = b.new_page(viewport={"width": 1050, "height": 890})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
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

    def until(condition, timeout=12):
        deadline = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < deadline, (page.locator("#status").inner_text(), errors)
            pump(0.1)

    def connected():
        return page.locator("#status").inner_text() == "На связи"

    ui = page.locator
    try:
        until(connected)
        pump(0.4)
        assert not s.requests, "Unexpected background model call"
        assert ui("#welcome").is_visible()
        ui("[data-icon=code]").click()
        field = ui("#kt-input")
        assert "Объясни" in field.input_value()
        field.fill("Сколько будет 317 + 29?")
        page.keyboard.press("Shift+Enter")
        page.keyboard.insert_text("Сохрани результат в answer.py.")
        page.keyboard.press("Enter")
        until(lambda: ui(".answer .snippet").count() and connected())
        pump(0.3)
        assert field.input_value() == ""
        assert ui("#context b").inner_text().endswith("256K")
        field.press("ArrowUp")
        assert "Сохрани результат в answer.py." in field.input_value()
        field.press("ArrowDown")
        assert field.input_value() == ""
        assert ui(".syntax-number").inner_text() == "346"
        assert ui(".snippet pre").inner_text() == "print(346)"
        assert len(s.requests) == 2 and "Сколько" in str(s.requests[0]["messages"])
        assert "Wrote answer.py" in str(s.requests[-1]["messages"])
        assert (cfg[1] / "answer.py").read_text() == "print(346)\n"
        assert term.get_stats()["binary_buffers"] and term.get_stats()["tx_acks"]
        ui(".snippet button").click()
        assert ui("#toast").inner_text() == "Скопировано"
        ui("summary").click()
        assert ui("details pre").is_visible()
        ui("#terminal").click()
        assert ui("#stage").is_visible()
        ui("#terminal").click()
        field.fill("Черновик")
        ui("#new").click()
        until(connected)
        assert ui("#welcome").is_visible()
        assert not field.input_value()
        ui("#history").click()
        until(lambda: ui(".session").count())
        ui("#search").fill("Тест поиска")
        assert not ui(".session").count()
        ui("#search").fill("сколько")
        ui(".session").click()
        until(connected)
        assert field.input_value() == "Черновик"
        assert ui(".snippet pre").inner_text() == "print(346)"
        ui("#expand").click()
        page.set_viewport_size({"width": 390, "height": 844})
        assert ui("#app").bounding_box()["height"] == 844
        assert ui("#scroll").evaluate("el=>el.scrollWidth===el.clientWidth")
        ui("#terminal").click()
        page.keyboard.type("unsent-terminal-draft")
        pump(0.3)
        page.keyboard.press("Alt+i")
        assert ui("#composer").is_visible()
        field.fill("Расскажи о файле")
        ui("#upload").set_input_files(
            {"name": "данные.txt", "mimeType": "text/plain", "buffer": b"test123"}
        )
        ui("#file").wait_for()
        s.answer = (
            "| A | B |\n|---|---|\n| 1 | 2 |\n\n"
            + ("Пример текста. " * 120)
            + "\n\n<img src=x onerror=alert()>"
        )
        ui("#send").click()
        until(lambda: ui(".answer table").count() and connected())
        assert "unsent-terminal-draft" not in str(s.requests[-1]["messages"])
        assert len(s.requests) == 3 and "test123" in str(s.requests[-1]["messages"])
        assert not ui(".answer img").count()
        assert ui(".user details").count() == 1
        ui("#scroll").evaluate("el=>el.scrollTop=0")
        ui("#down").click()
        ui("#down").wait_for(state="hidden")
        ui("#expand").click()
        # Leave the stream open and cancel through Pi's native Escape binding.
        s.pause = threading.Event()
        s.answer = "Незавершённый ответ"
        field.fill("Остановить ответ")
        page.keyboard.press("Enter")
        until(lambda: s.answer in ui("#feed").inner_text())
        assert ui("#send").get_attribute("data-icon") == "stop"
        field.fill("Следующий вопрос")
        page.keyboard.press("Escape")
        until(connected)
        assert "Ответ остановлен" in ui("#feed").inner_text()
        assert field.input_value() == "Следующий вопрос"
        s.pause.set()
        pump(0.5)
        assert term.get_stats()["inflight_bytes"] == 0
        assert not errors, errors
        print("Browser smoke passed", len(s.requests), term.get_stats())
    finally:
        term.close()
        b.close()
        s.shutdown()
        s.server_close()
