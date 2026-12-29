"""Portable private state. Only restore into a fresh root, after full verification."""

import hashlib
import json
import tempfile
import uuid
import zipfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

PREFIXES = ("workspace/", "sessions/")
LIMIT = 128 << 20
COUNT = 2048
MAX_PROJECT_FILE_BYTES = 512 << 10
MAX_PROJECT_BYTES = 64 << 20
MAX_PROJECT_FILES = 1024
MAX_MANIFEST_BYTES = 1 << 20
ARCHIVE_FORMAT = "ka-state-2"


def allowed(name: str) -> bool:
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


def _origin(kind: str, source: Path) -> str:
    return json.dumps([kind, str(source.resolve())])


def open_workspace(root: Path, archive: Path | None, project: Path | None) -> None:
    if root.exists():
        marker = root / ".origin"
        if archive or project:
            expected = _origin("restore", archive) if archive else _origin("project", project)
            if not marker.is_file() or marker.read_text() != expected:
                raise FileExistsError(
                    "A different workspace exists. Clear PROJECT and RESTORE to resume and export it first."
                )
        print(f"Resuming local workspace: {root}")
    elif archive:
        restore(archive, root, remember=True)
    elif project:
        import_project(project, root)


def import_project(source: Path, root: Path) -> None:
    """Import a private text project, never executable configuration or links."""
    if not source.is_dir() or source.is_symlink() or root.exists():
        raise ValueError("Expected project directory and fresh state")
    total = count = 0
    skipped = Counter()
    examples = []

    def skip(reason: str) -> None:
        skipped[reason] += 1
        if len(examples) < 10:
            examples.append(f"{name!r} ({reason})")

    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        for path in sorted(source.rglob("*")):
            name = "workspace/" + path.relative_to(source).as_posix()
            if path.is_symlink():
                skip("symlink")
                continue
            if path.is_dir():
                continue
            if not path.is_file() or not allowed(name):
                skip("excluded")
                continue
            if path.stat().st_size > MAX_PROJECT_FILE_BYTES:
                skip("over 512 KiB")
                continue
            data = path.read_bytes()
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                skip("invalid UTF-8")
                continue
            if b"\0" in data:
                skip("binary")
                continue
            total += len(data)
            count += 1
            if total > MAX_PROJECT_BYTES or count > MAX_PROJECT_FILES:
                raise ValueError("Project exceeds 64 MiB or 1024 text files")
            dest = Path(tmp) / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        if skipped:
            print(f"Skipped {skipped.total()} entries: {dict(skipped)}", *examples, sep="\n")
        if not count:
            raise ValueError("No supported text files")
        (Path(tmp) / ".origin").write_text(_origin("project", source))
        Path(tmp).rename(root)
    print(f"Imported {count} project files")


def _snapshot_files(root: Path) -> Iterator[tuple[str, Path]]:
    for prefix in PREFIXES:
        base = root / prefix
        if base.resolve() != base.absolute():
            raise ValueError(f"Linked state directory: {prefix}")
        for path in sorted(base.rglob("*")):
            name = path.relative_to(root).as_posix()
            if not allowed(name):
                continue
            if path.is_symlink():
                raise ValueError(name)
            if path.is_file():
                yield name, path


def snapshot(root: Path, output: Path) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    dest = output / f"kaggle-agent-state-{uuid.uuid4().hex}.zip"
    files = {}
    total = 0
    with tempfile.NamedTemporaryFile(dir=output, delete=False) as temp:
        path = Path(temp.name)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, source in _snapshot_files(root):
                total += source.stat().st_size
                if total > LIMIT or len(files) >= COUNT:
                    raise ValueError("State exceeds limits")
                data = source.read_bytes()
                files[name] = hashlib.sha256(data).hexdigest()
                z.writestr(name, data)
            z.writestr("manifest.json", json.dumps({"format": ARCHIVE_FORMAT, "files": files}))
        path.replace(dest)
        return dest
    finally:
        path.unlink(missing_ok=True)


def _read_manifest(archive: zipfile.ZipFile) -> dict[str, str]:
    entries = archive.infolist()
    if len(entries) > COUNT + 1:
        raise ValueError("Invalid archive bounds")
    names = set(archive.namelist())
    if (
        len(names) != len(entries)
        or sum(entry.file_size for entry in entries) > LIMIT + MAX_MANIFEST_BYTES
        or archive.getinfo("manifest.json").file_size > MAX_MANIFEST_BYTES
    ):
        raise ValueError("Invalid archive bounds")
    manifest = json.loads(archive.read("manifest.json"))
    files = manifest["files"]
    if manifest["format"] != ARCHIVE_FORMAT or set(files) != names - {"manifest.json"}:
        raise ValueError("Invalid manifest")
    return files


def restore(archive: Path, root: Path, *, remember: bool = False) -> None:
    if root.exists():
        raise FileExistsError(root)
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        for name, digest in _read_manifest(z).items():
            if not allowed(name):
                raise ValueError(name)
            data = z.read(name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(name)
            p = Path(tmp) / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        if remember:
            (Path(tmp) / ".origin").write_text(_origin("restore", archive))
        Path(tmp).rename(root)
