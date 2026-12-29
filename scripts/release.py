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
BUNDLE_PATTERNS = (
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
)


def _bundle(root: Path) -> bytes:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as z:
        for pattern in BUNDLE_PATTERNS:
            for p in sorted(root.glob(pattern)):
                z.writestr(
                    zipfile.ZipInfo(p.relative_to(root).as_posix()),
                    p.read_bytes(),
                    zipfile.ZIP_DEFLATED,
                )
    return payload.getvalue()


def build(dest: Path, *, root: Path = ROOT, revision: str | None = None) -> None:
    nb = json.loads((root / "notebooks/Kaggle_Launcher.ipynb").read_text())
    data = _bundle(root)
    digest = hashlib.sha256(data).hexdigest()
    revision = (
        revision
        or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    )
    config, bootstrap = nb["cells"][1:3]
    config["source"][0] = 'REF = "embedded"  # Keep this setting for offline use.\n'
    bootstrap["metadata"]["jupyter"] = {"source_hidden": True}
    bootstrap["source"][0] = (
        f'BUNDLE, DIGEST, REVISION = "{base64.b64encode(data).decode()}", "{digest}", "{revision}"\n'
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(nb, ensure_ascii=False, indent=1) + "\n")
    print(dest, hashlib.sha256(dest.read_bytes()).hexdigest())


if __name__ == "__main__":
    build(Path(sys.argv[1]))
