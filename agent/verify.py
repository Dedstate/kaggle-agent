"""Static checks only. Never import or execute the workspace."""

import json
import subprocess
import sys
from pathlib import Path


def verify(file):
    raw = file.read_bytes()
    if not raw or len(raw) > 512 * 1024 or b"\0" in raw:
        raise ValueError("Empty, binary or oversized output")
    text = raw.decode("utf-8")
    if file.suffix == ".py":
        compile(text, str(file), "exec")
        return "Python compilation passed"
    if file.suffix in (".json", ".ipynb"):
        data = json.loads(text)
        if file.suffix == ".ipynb":
            for i, cell in enumerate(data["cells"]):
                if cell["cell_type"] == "code":
                    compile("".join(cell["source"]), f"cell-{i}", "exec")
        return "JSON and code cells valid"
    if file.suffix in (".mjs", ".js", ".cjs"):
        proc = subprocess.run(
            ["node", "--check", str(file)], check=False, capture_output=True, timeout=3
        )
        if proc.returncode:
            raise ValueError(proc.stderr.decode(errors="replace")[:600])
        return "JavaScript syntax passed"
    return "UTF-8 and size only. No language checks."


if __name__ == "__main__":
    try:
        print(verify(Path(sys.argv[1])))
    except (
        OSError,
        SyntaxError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"{type(exc).__name__}: {exc}")
        sys.exit(1)
