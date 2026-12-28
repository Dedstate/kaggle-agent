"""Bundle only runtime sources into an importable notebook."""

import base64
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(dest):
    nb = json.loads((ROOT / "notebooks/Kaggle_Launcher.ipynb").read_text())
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as z:
        for pattern in (
            "LICENSE",
            "agent/*.py",
            "agent/*.ts",
            "vendor/oppi/LICENSE",
            "vendor/oppi/extension/oppi.ts",
            "agent/ui/*.html",
            "agent/ui/*.css",
            "agent/ui/*.js",
            "agent/ui/package*.json",
            "package*.json",
        ):
            for p in sorted(ROOT.glob(pattern)):
                z.writestr(
                    zipfile.ZipInfo(p.relative_to(ROOT).as_posix()),
                    p.read_bytes(),
                    zipfile.ZIP_DEFLATED,
                )
    data = payload.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    nb["cells"][1]["source"][0] = 'REF = "embedded"  # main или полный git SHA для обновления\n'
    nb["cells"][2]["metadata"]["jupyter"] = {"source_hidden": True}
    nb["cells"][2]["source"][0] = (
        f'BUNDLE, DIGEST, REVISION = "{base64.b64encode(data).decode()}", "{digest}", "{revision}"\n'
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(nb, ensure_ascii=False, indent=1) + "\n")
    print(dest, hashlib.sha256(dest.read_bytes()).hexdigest())


if __name__ == "__main__":
    build(Path(sys.argv[1]))
