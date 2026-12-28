"""Portable private state. Only restore into a fresh root, after full verification."""

import hashlib
import json
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath

PREFIXES = (
    "workspace/",
    "sessions/",
    "uploads/",
    "agent/pi-hermes-memory/",
    "agent/projects-memory/",
    "agent/pi-shake/",
    "audit/",
)
LIMIT = 128 << 20
COUNT = 2048


def allowed(name):
    p = PurePosixPath(name)
    return (
        name.startswith(PREFIXES)
        and p.as_posix() == name
        and not p.is_absolute()
        and "\\" not in name
        and not any(part.startswith(".") for part in p.parts)
        and p.name.lower() not in ("auth.json", "kaggle.json")
        and not {"node_modules", "__pycache__", "venv"}.intersection(p.parts)
        and p.suffix.lower() not in (".key", ".pem", ".gguf")
    )


def import_project(source, root):
    """Import a private text project, never executable configuration or links."""
    if not source.is_dir() or source.is_symlink() or root.exists():
        raise ValueError("Expected project directory and fresh state")
    total = count = 0
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        for path in sorted(source.rglob("*")):
            name = "workspace/" + path.relative_to(source).as_posix()
            if path.is_symlink() or not path.is_file() or not allowed(name):
                continue
            size = path.stat().st_size
            if size > 512 * 1024:
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            if "\0" in text:
                continue
            total += size
            count += 1
            if total > LIMIT // 2 or count > COUNT // 2:
                raise ValueError("Project exceeds 64 MiB or 1024 text files")
            dest = Path(tmp) / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        if not count:
            raise ValueError("No supported text files")
        Path(tmp).rename(root)
    print(f"Imported {count} project files")


def snapshot(root, output):
    output.mkdir(parents=True, exist_ok=True)
    dest = output / f"kaggle-agent-state-{uuid.uuid4().hex}.zip"
    files = {}
    total = 0
    with tempfile.NamedTemporaryFile(dir=output, delete=False) as temp:
        path = Path(temp.name)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for prefix in PREFIXES:
                base = root / prefix
                if base.resolve() != base.absolute():
                    raise ValueError(f"Linked state directory: {prefix}")
                for p in sorted(base.rglob("*")):
                    name = p.relative_to(root).as_posix()
                    if not allowed(name):
                        continue
                    if p.is_symlink():
                        raise ValueError(name)
                    if not p.is_file():
                        continue
                    total += p.stat().st_size
                    if total > LIMIT or len(files) >= COUNT:
                        raise ValueError("State exceeds limits")
                    data = p.read_bytes()
                    files[name] = hashlib.sha256(data).hexdigest()
                    z.writestr(name, data)
            z.writestr("manifest.json", json.dumps({"format": "ka-state-2", "files": files}))
        path.replace(dest)
        return dest
    finally:
        path.unlink(missing_ok=True)


def restore(archive, root):
    if root.exists():
        raise FileExistsError(root)
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        entries = z.infolist()
        if (
            len(entries) > COUNT + 1
            or len(set(z.namelist())) != len(entries)
            or sum(i.file_size for i in entries) > LIMIT + (1 << 20)
            or z.getinfo("manifest.json").file_size > 1 << 20
        ):
            raise ValueError("Invalid archive bounds")
        manifest = json.loads(z.read("manifest.json"))
        files = manifest["files"]
        if manifest["format"] != "ka-state-2" or set(files) != set(z.namelist()) - {
            "manifest.json"
        }:
            raise ValueError("Invalid manifest")
        for name, digest in files.items():
            if not allowed(name):
                raise ValueError(name)
            data = z.read(name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(name)
            p = Path(tmp) / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        Path(tmp).rename(root)
