"""Kaggle entry points. No server starts on import."""

import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from . import eval as mini_eval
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

    def stop(self):
        try:
            if self.term:
                self.term.close()
                self.term = None
        finally:
            if self.server:
                self.server.stop()
                self.server = None

    def finish(self):
        self.stop()
        archive = snapshot(self.state, self.output / "exports")
        # Leave the raw private data only in the temporary filesystem.
        self.state.rename(self.work / f"saved-{uuid.uuid4().hex}")
        shutil.rmtree(self.runtime)
        return archive

    def launch(self, inputs, speculative, options, action, archive, project):
        if action != "doctor":
            require_t4()
        binary = unpack_runtime(inputs, self.runtime)
        if action == "doctor":
            subprocess.run([binary, "--version"], env=server_env(binary), timeout=15, check=True)
            if any(inputs.rglob("model-v2.json")):
                print("Verified", models(inputs, speculative))
            preflight(*configure(self.runtime, self.state, 1, **options))
            print("Pi, Guard, extensions, SQLite FTS5 ready")
            return
        paths = models(inputs, speculative)
        if archive and project:
            raise ValueError("Choose either RESTORE or PROJECT")
        if archive:
            restore(Path(archive), self.state)
        elif project:
            if self.state.exists():
                raise FileExistsError(self.state)
            import_project(Path(project), self.state)
        elif self.state.exists():
            print(f"Resuming existing local state: {self.state}")
        self.server = Server(binary, paths, self.output / "llama.log")
        config = configure(self.runtime, self.state, self.server.port, **options)
        preflight(*config)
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
    inputs=Path("/kaggle/input"),
    output=Path("/kaggle/working"),
):
    output.mkdir(parents=True, exist_ok=True)
    if action == "model":
        prepare_model(output / "model", speculative)
        print("MODEL READY")
    elif action == "runtime":
        prepare_runtime(output / "runtime")
        print("RUNTIME READY")
    elif action in ("chat", "eval", "doctor"):
        if action != "chat" and (archive or project):
            raise ValueError("RESTORE and PROJECT are for chat only")
        # Pi session and Shake references can contain absolute paths.
        state = Path(tempfile.gettempdir()) / "kaggle-agent-state-v2" if action == "chat" else None
        work = Path(tempfile.mkdtemp(prefix="ka-"))
        session = Session(work, output, revision, state)
        options = {"mode": mode, "shake": shake, "memory": memory, "mcp": mcp}
        try:
            session.launch(inputs, speculative, options, action, archive, project)
            if action == "chat":
                return session
        finally:
            if not session.term:
                shutil.rmtree(work)
    else:
        raise ValueError(action)
