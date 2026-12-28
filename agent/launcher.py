"""Kaggle entry points. No server starts on import."""

import json
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import asdict
from pathlib import Path

from . import dataset
from . import eval as mini_eval
from .inference import Inference
from .pi import configure, preflight
from .server import Server, require_t4, server_env
from .state import import_project, restore, snapshot
from .stores import models, prepare_model, prepare_runtime, unpack_runtime


class Session:
    def __init__(self, work, output, revision, state=None):
        self.work, self.output, self.revision = work, output, revision
        self.runtime = work / "runtime"
        self.state = state or work / "state"
        self.server = self.term = None
        self.relay = None
        self.dataset = None
        self.version = None

    def stop(self):
        try:
            if self.term:
                self.term.close()
                self.term = None
        finally:
            if self.relay:
                self.relay.close()
                self.relay = None
            if self.server:
                self.server.stop()
                self.server = None

    def finish(self):
        self.stop()
        if self.dataset:
            folder = self.work / "pending"
            if not (folder / dataset.FILE).exists():
                snapshot(self.state, folder).rename(folder / dataset.FILE)
            version = dataset.sync(self.dataset, folder, self.version)
            archive = f"{self.dataset}/versions/{version} (verified)"
            shutil.rmtree(folder)
        else:
            archive = snapshot(self.state, self.output / "exports")
        # Leave the raw private data only in the temporary filesystem.
        self.state.rename(self.work / f"saved-{uuid.uuid4().hex}")
        shutil.rmtree(self.runtime)
        return archive

    def load_state(self, ref, archive, project):
        marker = self.state / "dataset.json"
        if self.state.exists():
            if archive or project:
                raise FileExistsError(self.state)
            saved, version = json.loads(marker.read_text()) if marker.exists() else (None, None)
            if ref != saved:
                raise ValueError("Local session belongs to another State Store")
            self.dataset, self.version = saved, version
            print(f"Resuming existing local state: {self.state}")
            return
        if ref:
            if archive:
                raise ValueError("Choose STATE_DATASET or RESTORE")
            with tempfile.TemporaryDirectory(dir=self.work) as tmp:
                version = dataset.sync(ref, Path(tmp))
                if version:
                    if project:
                        raise ValueError("PROJECT requires an empty State Store")
                    restore(Path(tmp) / dataset.FILE, self.state)
                elif project:
                    import_project(Path(project), self.state)
                else:
                    self.state.mkdir()
            marker.write_text(json.dumps([ref, version]))
            self.dataset, self.version = ref, version
        elif archive:
            if project:
                raise ValueError("Choose either RESTORE or PROJECT")
            restore(Path(archive), self.state)
        elif project:
            import_project(Path(project), self.state)

    def launch(self, inputs, speculative, options, action, archive, project, ref):
        if action != "doctor":
            require_t4()
        binary = unpack_runtime(inputs, self.runtime)
        if action == "doctor":
            subprocess.run([binary, "--version"], env=server_env(binary), timeout=15, check=True)
            if any(inputs.rglob("model-v2.json")):
                print("Verified", models(inputs, speculative))
            config = configure(self.runtime, self.state, 1, **options)
            preflight(*config)
            print("Pi bash", config[2]["KA_BASH"])
            if options["web"]:
                from .web import check

                check(self.state / "agent/mcp.json")
            print("Pi, Guard, extensions, SQLite FTS5 ready")
            return
        paths = models(inputs, speculative)
        if action == "chat":
            self.load_state(ref, archive, project)
        self.server = Server(
            binary, paths, self.output / "llama.log", inference=options["inference"]
        )
        config = configure(self.runtime, self.state, self.server.port, **options)
        preflight(*config)
        if options["bash"] == "auto":
            options["bash"] = "required" if config[2]["KA_BASH"] == "isolated" else "off"
        try:
            self.server.start()
            if action == "eval":
                try:
                    report = mini_eval.run(
                        self.server, self.runtime, self.output / "eval", options, self.revision
                    )
                    print(
                        f"Mini-Eval {report['passed']}/{len(report['cases'])}, acceptance={report['acceptance']}"
                    )
                finally:
                    self.stop()
                return
            from .tui import KaggleCommTerminalV3

            self.term = KaggleCommTerminalV3(*config)
            self.term.show()
        except BaseException:
            self.stop()
            raise


def launch(
    action,
    revision,
    speculative=True,
    archive=None,
    project=None,
    mode="coding",
    shake=False,
    memory=True,
    mcp=True,
    state_dataset=None,
    web=None,
    tavily_key=False,
    bash="auto",
    dependencies=None,
    inference=None,
    inputs=Path("/kaggle/input"),
    output=Path("/kaggle/working"),
):
    if bash == "native" and (state_dataset is not None or tavily_key):
        raise ValueError('BASH="native" requires STATE_DATASET=None and TAVILY_KEY=False')
    output.mkdir(parents=True, exist_ok=True)
    if action == "model":
        prepare_model(output / "model", speculative)
        print("MODEL READY")
    elif action == "runtime":
        prepare_runtime(output / "runtime")
        print("RUNTIME READY")
    elif action in ("chat", "eval", "doctor"):
        if type(tavily_key) is not bool:
            raise ValueError("TAVILY_KEY must be True or False. Put the key in Kaggle Secrets.")
        if tavily_key and not web:
            raise ValueError("Set WEB to https://api.tavily.com to use TAVILY_API_KEY")
        if (action != "chat" and (archive or project or state_dataset)) or (
            action == "eval" and web
        ):
            raise ValueError("State inputs require chat. WEB requires chat or doctor.")
        profile = asdict(Inference(**(inference or {})))
        print("Inference", profile)
        # Pi session and Shake references can contain absolute paths.
        state = Path(tempfile.gettempdir()) / "kaggle-agent-state-v2" if action == "chat" else None
        work = Path(tempfile.mkdtemp(prefix="ka-"))
        session = Session(work, output, revision, state)
        options = {
            "mode": mode,
            "shake": shake,
            "memory": memory,
            "mcp": mcp,
            "web": web,
            "bash": bash,
            "dependencies": str(dependencies) if dependencies else None,
            "inference": profile,
        }
        try:
            if web:
                from .web import Relay

                session.relay = Relay(work / "web.sock", web, tavily_key)
                options["web_socket"] = session.relay.server_address
            session.launch(inputs, speculative, options, action, archive, project, state_dataset)
            if action == "chat":
                return session
        finally:
            if not session.term:
                session.stop()
                shutil.rmtree(work)
    else:
        raise ValueError(action)
