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
    page = b.new_page(viewport={"width": 1280, "height": 844})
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
        ui(".reasoning summary").click()
        assert "plan step 0" in ui(".reasoning pre").inner_text()
        ui(".reasoning summary").click()
        ui(".tool > summary").click()
        assert ui(".tool .result").is_visible()
        assert "Wrote answer.py" in ui(".tool .result").inner_text()
        assert ui(".tool .arguments").is_hidden()
        ui(".tool .params summary").click()
        assert ui(".tool .arguments").is_visible()
        assert "answer.py" in ui(".tool .arguments").inner_text()
        assert ui("#context b").inner_text().endswith(" / 256K")
        ui("#split").click()
        assert ui("#stage").is_visible() and ui("#composer").is_visible()
        assert ui("main").bounding_box()["width"] < ui("#body").bounding_box()["width"]
        assert ui(".pane-title:visible").count() == 2
        ui("#stage .xterm-helper-textarea").focus()
        assert ui(".terminal-pane:focus-within").count() == 1
        page.set_viewport_size({"width": 900, "height": 844})
        ui('#split[aria-pressed="false"]').wait_for(state="attached")
        assert ui("#split").is_hidden() and ui("#stage").is_hidden()
        assert field.evaluate("el => el.matches(':focus')")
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
        ui("#search").press("Escape")
        assert ui("#panel").is_hidden()
        assert ui("#history").evaluate("el => el.matches(':focus')")
        ui("#history").click()
        until(lambda: ui(".session").count())
        ui("#search").fill("Тест поиска")
        assert not ui(".session").count()
        ui("#search").fill("сколько")
        ui("#search").press("ArrowDown")
        page.keyboard.press("Enter")
        until(connected)
        assert field.input_value() == "Черновик"
        assert "answer.py" in ui(".tool > summary").inner_text()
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
        # Drive deterministically reordered UI events, independent of Pi's model latency.
        page.evaluate("""() => {
          window.pushEvent = fields => comm.onMsg({content:{data:{t:"chat",...fields}}});
          const schedule = window.setTimeout;
          window.setTimeout = (fn, delay, ...args) => {
            if (delay === 30000) window.lateTimeout = fn;
            return schedule(fn, delay, ...args);
          };
          comm.send = d => {
            if (d.t === "abort") window.chatAborted = true;
            if (d.t === "prompt") {
              window.requestId = d.id;
              pushEvent({kind:"busy",id:d.id});
            }
          };
        }""")
        field.fill("Sync")
        ui("#send").click()
        page.evaluate("lateTimeout()")
        assert field.input_value() == ""
        assert "Нет подтверждения" not in ui("#toast").inner_text()
        assert ui("#send").is_enabled()

        def event(kind, **kwargs):
            page.evaluate("pushEvent", dict(kind=kind, **kwargs))

        event("thinking_delta", text="Начало")
        ui(".reasoning summary").last.click()
        event("thinking_delta", text=" <b>конец</b>")
        assert ui(".reasoning pre").last.inner_text() == "Начало <b>конец</b>"
        page.wait_for_timeout(1150)
        assert "0:01" in ui(".reasoning summary").last.inner_text()
        event("thinking_end")
        assert "Рассуждение" in ui(".reasoning summary").last.inner_text()
        path = "src/" + "long_path/" * 9 + "a.py"
        event("tool", id="edit", name="edit", args=path, subject=path)
        card = ui(".tool").last
        assert card.locator("strong").evaluate(
            "el => el.clientHeight <= Math.ceil(parseFloat(getComputedStyle(el).lineHeight))"
        )
        card.locator(":scope > summary").click()
        assert "В работе" in card.inner_text()
        event(
            "message",
            row=dict(
                role="toolResult",
                id="edit",
                name="edit",
                text=f"Edited {path} (1 replacement). Changed lines (- old, + new):\n-1 old\n+1 new",
            ),
        )
        assert "Changed lines" not in card.locator(".result").inner_text()
        assert card.locator(".added").inner_text().strip() == "+1 new"
        assert card.locator(".removed").inner_text().strip() == "-1 old"
        assert "Готово" in card.inner_text()
        assert (
            card.locator(".outcome svg").evaluate("el => getComputedStyle(el).transform") == "none"
        )
        assert card.evaluate("el => el.scrollWidth === el.clientWidth")
        page.set_viewport_size({"width": 1280, "height": 844})
        ui("#split").click()
        ui("#stage .xterm-helper-textarea").press("Escape")
        assert not page.evaluate("window.chatAborted")
        assert ui("#split").get_attribute("aria-pressed") == "true"
        ui("#split").click()
        first = "Stable **block**.\n\n```python\nprint(12)\n\n"
        event("delta", text=first)
        stable = ui(".answer").last.locator("p")
        stable.wait_for()
        stable.evaluate("el => el.dataset.retained = 'yes'")
        rest = "print(34)\n```\n\nLast *line*."
        event("delta", text=rest)
        ui(".answer").last.locator("em").wait_for()
        assert stable.first.get_attribute("data-retained") == "yes"
        event("message", row={"role": "assistant", "text": first + rest})
        event("idle", usage=12345)
        assert stable.first.get_attribute("data-retained") == "yes"
        assert ui(".answer").last.locator("pre").inner_text() == "print(12)\n\nprint(34)"
        assert "".join(ui("#context b").inner_text().split()) == "12345/256K"
        page.evaluate("""() => {
          window.oldChannel = window.comm;
          window.comm.send = () => {};
        }""")
        field.fill("не потерять")
        ui("#send").click()
        event("rejected", id=page.evaluate("requestId"))
        assert field.input_value() == ""
        page.evaluate("comm.onClose()")
        assert field.input_value() == "не потерять"
        assert ui("#send").is_disabled() and ui("#reconnect").is_visible()
        page.evaluate("""() => {
          window.comm = {send(){},open(){},close(){window.disposed = true}};
          jupyterapp.shell.currentWidget.sessionContext.session.kernel.connectionStatusChanged = {
            connect(fn){ window.statusChange = fn }, disconnect(){ window.statusChange = null }
          };
        }""")
        ui("#reconnect").click()
        event("ready", session="abc", rows=[])
        page.evaluate("oldChannel.onClose()")
        assert connected()
        page.evaluate("statusChange(null,'disconnected')")
        assert ui("#reconnect").is_visible() and ui("#new").is_disabled()
        assert page.evaluate("statusChange === null")
        page.evaluate("""() => {
          delete window.jupyterapp;
          window.Jupyter = {notebook:{kernel:{comm_manager:{new_comm(){ return {
            on_msg(fn){window.classicMessage=fn}, on_close(fn){window.classicClose=fn},
            send(){},close(){window.disposed=true}
          }}}}}};
        }""")
        ui("#reconnect").click()
        page.evaluate(
            "classicMessage({content:{data:{t:'chat',kind:'ready',rows:[],session:'abc'}}})"
        )
        assert connected()
        page.evaluate("classicClose()")
        assert ui("#reconnect").is_visible()
        ui("#reconnect").click()
        ui("#expand").click()
        page.evaluate("document.querySelector('[id^=ka-]').remove()")
        page.wait_for_function("window.disposed === true")
        assert not ui("#app").count()
        assert not errors, errors
        print("Browser smoke passed", len(s.requests), term.get_stats())
    finally:
        term.close()
        b.close()
        s.shutdown()
        s.server_close()
