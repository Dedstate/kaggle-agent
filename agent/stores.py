"""Read-only Model and Runtime stores. Publish the manifest last."""

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from http.client import IncompleteRead
from pathlib import Path
from urllib.request import Request, urlopen

from .gguf import validate

ROOT = Path(__file__).resolve().parents[1]
NODE = "v22.22.2"
BUILD = "b13735"
NODE_FILE = f"node-{NODE}-linux-x64.tar.xz"
ARCHIVES = {
    NODE_FILE: "88fd1ce767091fd8d4a99fdb2356e98c819f93f3b1f8663853a2dee9b438068a",
    "llama-b13735-bin-ubuntu-cuda-12.8-x64.tar.gz": "bd4ce2622f04f70830666ab950cafa612f95a48563fa98e449fd491fb0dee8f3",
    "cudart-llama-b13735-bin-ubuntu-cuda-12.8-x64.tar.gz": "a1c0c77693bef84a9fba2ca7accec1a8998381a1a02622f18657be0bca5dc351",
}
REPOSITORY = "meta-models/Muse-Glimmer-1.5-30B-GGUF"
REVISION = "916bf4e6737f6e99751310a7d4c569f21da516aa"
WEIGHTS = {
    "model": {
        "repository": REPOSITORY,
        "revision": REVISION,
        "filename": "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
        "size": 15686273440,
        "sha256": "ded20b3bb3e98b9872a53e6e4c59b4b2e4c77d793c9559ac5c534d415addeb91",
    },
    "draft": {
        "repository": REPOSITORY,
        "revision": REVISION,
        "filename": "dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
        "size": 1883980192,
        "sha256": "f60ab6dee1087d830cea161e8b9aa0190fe4e1dd857a78caa892aa2664f461d2",
    },
}
HF = "https://huggingface.co"


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, obj):
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False))
    tmp.replace(path)


def download(url, dest, digest, size=None):
    if dest.is_symlink():
        raise ValueError("Linked download destination")
    if dest.exists():
        if sha(dest) == digest:
            return
        raise ValueError(f"Existing file differs: {dest}")
    part = dest.with_name(dest.name + ".part")
    if part.is_symlink():
        raise ValueError("Linked download destination")
    if size:
        download_ranges(url, part, size)
    else:
        with urlopen(url, timeout=180) as src, part.open("wb") as out:
            shutil.copyfileobj(src, out, 8 << 20)
    if (size and part.stat().st_size != size) or sha(part) != digest:
        part.unlink(missing_ok=True)
        raise ValueError(f"Size or SHA-256 mismatch: {dest.name}")
    part.replace(dest)


def download_ranges(url, part, size, chunk=256 << 20):
    """Resume long model transfers. Never publish before full SHA-256 verification."""
    pos = part.stat().st_size if part.exists() else 0
    if pos > size or shutil.disk_usage(part.parent).free < size - pos:
        raise OSError(f"Invalid partial download or insufficient space for {part.name}")
    failures = 0
    while pos < size:
        end = min(size, pos + chunk) - 1
        req = Request(url, headers={"Range": f"bytes={pos}-{end}"})
        try:
            with urlopen(req, timeout=180) as src:
                if src.status == 206:
                    if src.headers.get("Content-Range") != f"bytes {pos}-{end}/{size}":
                        raise ValueError("Wrong Content-Range")
                elif pos or end != size - 1:
                    raise ValueError("Model server did not honor range")
                with part.open("ab") as out:
                    shutil.copyfileobj(src, out, 8 << 20)
            if part.stat().st_size != end + 1:
                raise IncompleteRead(b"")
            failures = 0
        except (OSError, IncompleteRead):
            failures += 1
            if failures >= 4:
                raise
            time.sleep(2**failures)
        pos = part.stat().st_size if part.exists() else 0
        print(f"{part.name}: {pos / size:.1%}", flush=True)


def prepare_model(out):
    out.mkdir(parents=True, exist_ok=True)
    (out / "model-v2.json").unlink(missing_ok=True)
    for spec in WEIGHTS.values():
        print(spec, flush=True)
        download(
            "{}/{repository}/resolve/{revision}/{filename}".format(HF, **spec),
            out / spec["filename"],
            spec["sha256"],
            spec["size"],
        )
    validate({role: out / spec["filename"] for role, spec in WEIGHTS.items()})
    write_json(out / "model-v2.json", WEIGHTS)


def locate(root, name):
    matches = list(root.rglob(name))
    if len(matches) != 1:
        raise ValueError(f"Expected one {name} under {root}, found {len(matches)}")
    return matches[0]


def models(root):
    manifest = locate(root, "model-v2.json")
    specs = json.loads(manifest.read_text())
    if "draft" not in specs:
        raise ValueError("DFlash-2 requires a compatible draft GGUF in Model Store")
    paths = {}
    for role, spec in WEIGHTS.items():
        if spec != specs.get(role):
            raise ValueError(f"Unexpected {role} revision or digest")
        name = spec["filename"]
        file = manifest.parent / name
        with file.open("rb") as f:
            if (
                f.read(4) != b"GGUF"
                or file.stat().st_size != spec["size"]
                or sha(file) != spec["sha256"]
            ):
                raise ValueError(f"Corrupt {name}")
        paths[role] = file
    validate(paths)
    return paths


def node_bin(root):
    return root / f"node-{NODE}-linux-x64/bin"


def node_env(root):
    return dict(os.environ, PATH=f"{node_bin(root)}:{os.defpath}:/usr/local/bin")


# Keep terminal dependencies out of Oppi's exact Pi dependency tree.
PACKAGES = (Path("."), Path("agent/ui"))


def locks():
    return {str(p): sha(ROOT / p / "package-lock.json") for p in PACKAGES}


def prepare_runtime(out):
    out.mkdir(parents=True, exist_ok=True)
    (out / "runtime-v3.json").unlink(missing_ok=True)
    for name, digest in ARCHIVES.items():
        base = (
            f"https://nodejs.org/dist/{NODE}"
            if name == NODE_FILE
            else f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}"
        )
        download(f"{base}/{name}", out / name, digest)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with tarfile.open(out / NODE_FILE) as tf:
            tf.extractall(work, filter="data")
        env = dict(node_env(work), npm_config_cache=str(work / "cache"))
        with tarfile.open(out / "pi.part", "w:gz", compresslevel=2) as tf:
            for package in PACKAGES:
                folder = work / package
                folder.mkdir(parents=True, exist_ok=True)
                for file in ("package.json", "package-lock.json"):
                    shutil.copy(ROOT / package / file, folder)
                subprocess.run(
                    ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                    cwd=folder,
                    env=env,
                    check=True,
                    timeout=600,
                )
                tf.add(folder / "node_modules", arcname=str(package / "node_modules"))
        (out / "pi.part").replace(out / "pi.tgz")
    write_json(
        out / "runtime-v3.json",
        {
            "locks": locks(),
            "files": {**ARCHIVES, "pi.tgz": sha(out / "pi.tgz")},
        },
    )


def unpack_runtime(root, dest):
    manifest = locate(root, "runtime-v3.json")
    info = json.loads(manifest.read_text())
    if info["locks"] != locks():
        raise ValueError("Runtime lock changed. Rebuild Runtime Store.")
    dest.mkdir(parents=True, exist_ok=False)
    for name, digest in {**ARCHIVES, "pi.tgz": info["files"]["pi.tgz"]}.items():
        file = manifest.parent / name
        if sha(file) != digest:
            raise ValueError(f"Runtime digest mismatch: {name}")
        with tarfile.open(file) as tf:
            tf.extractall(dest, filter="data")
    return locate(dest, "llama-server")
