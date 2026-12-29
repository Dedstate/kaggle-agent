"""Read-only Model and Runtime stores. Publish the manifest last."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from http.client import IncompleteRead
from pathlib import Path
from threading import Event
from urllib.request import Request, urlopen

from .gguf import validate
from .timings import measure

ROOT = Path(__file__).resolve().parents[1]
MODEL_MANIFEST = "model-v2.json"
RUNTIME_MANIFEST = "runtime-v3.json"
COPY_BUFFER = 8 << 20
RANGE_BYTES = 256 << 20
DOWNLOAD_TIMEOUT = 180
MAX_ATTEMPTS = 4
NPM_TIMEOUT = 600

NODE = "v22.22.2"
BUILD = "b13735"
NODE_FILE = f"node-{NODE}-linux-x64.tar.xz"
ARCHIVES = {
    NODE_FILE: "88fd1ce767091fd8d4a99fdb2356e98c819f93f3b1f8663853a2dee9b438068a",
    "llama-b13735-bin-ubuntu-cuda-12.8-x64.tar.gz": "bd4ce2622f04f70830666ab950cafa612f95a48563fa98e449fd491fb0dee8f3",
    "cudart-llama-b13735-bin-ubuntu-cuda-12.8-x64.tar.gz": "a1c0c77693bef84a9fba2ca7accec1a8998381a1a02622f18657be0bca5dc351",
}
# Static x86-64 Linux builds from the upstream projects. Keep separate from
# server archives so they are prepared and loaded on the agent side.
SEARCH_TOOLS = {
    "fd-v10.5.2-x86_64-unknown-linux-musl.tar.gz": (
        "fd", "https://github.com/sharkdp/fd/releases/download/v10.5.2",
        "7e2d07fa2b8807642aaec67b7e2972a9fbe4db26fcb340a7372392db42b26694",
        ("LICENSE-APACHE", "LICENSE-MIT"),
    ),
    "ripgrep-16.0.0-x86_64-unknown-linux-musl.tar.gz": (
        "rg", "https://github.com/BurntSushi/ripgrep/releases/download/16.0.0",
        "54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0",
        ("LICENSE-MIT", "UNLICENSE", "COPYING"),
    ),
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


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path: Path, obj: object) -> None:
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False))
    tmp.replace(path)


def download(url: str, dest: Path, digest: str, size: int | None = None) -> None:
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
        with urlopen(url, timeout=DOWNLOAD_TIMEOUT) as src, part.open("wb") as out:
            shutil.copyfileobj(src, out, COPY_BUFFER)
    if (size and part.stat().st_size != size) or sha(part) != digest:
        part.unlink(missing_ok=True)
        raise ValueError(f"Size or SHA-256 mismatch: {dest.name}")
    part.replace(dest)


def _append_range(url: str, part: Path, start: int, end: int, size: int) -> None:
    request = Request(url, headers={"Range": f"bytes={start}-{end}"})
    with urlopen(request, timeout=DOWNLOAD_TIMEOUT) as src:
        if src.status == 206:
            if src.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                raise ValueError("Wrong Content-Range")
        elif start != 0 or end != size - 1:
            raise ValueError("Model server did not honor range")
        with part.open("ab") as out:
            shutil.copyfileobj(src, out, COPY_BUFFER)
    if part.stat().st_size != end + 1:
        raise IncompleteRead(b"")


def download_ranges(url: str, part: Path, size: int, chunk: int = RANGE_BYTES) -> None:
    """Resume long model transfers. Never publish before full SHA-256 verification."""
    pos = part.stat().st_size if part.exists() else 0
    if pos > size or shutil.disk_usage(part.parent).free < size - pos:
        raise OSError(f"Invalid partial download or insufficient space for {part.name}")
    failures = 0
    while pos < size:
        end = min(size, pos + chunk) - 1
        try:
            _append_range(url, part, pos, end, size)
            failures = 0
        except (OSError, IncompleteRead):
            failures += 1
            if failures >= MAX_ATTEMPTS:
                raise
            time.sleep(2**failures)
        pos = part.stat().st_size if part.exists() else 0
        print(f"{part.name}: {pos / size:.1%}", flush=True)


def prepare_model(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / MODEL_MANIFEST).unlink(missing_ok=True)
    for spec in WEIGHTS.values():
        print(spec, flush=True)
        download(
            "{}/{repository}/resolve/{revision}/{filename}".format(HF, **spec),
            out / spec["filename"],
            spec["sha256"],
            spec["size"],
        )
    validate({role: out / spec["filename"] for role, spec in WEIGHTS.items()})
    write_json(out / MODEL_MANIFEST, WEIGHTS)


def find_stores(root: Path, *, optional_model: bool = False) -> tuple[Path, Path | None]:
    found = {RUNTIME_MANIFEST: [], MODEL_MANIFEST: []}
    for folder, _, files in os.walk(root):
        for name in found.keys() & files:
            found[name].append(Path(folder) / name)
    for name, matches in found.items():
        if len(matches) != 1 and not (optional_model and name == MODEL_MANIFEST and not matches):
            raise ValueError(f"Expected one {name} under {root}, found {len(matches)}")
    return found[RUNTIME_MANIFEST][0], next(iter(found[MODEL_MANIFEST]), None)


def _manifest(root: Path, name: str) -> Path:
    if root.name == name and root.is_file():
        return root
    matches = list(root.rglob(name))
    if len(matches) != 1:
        raise ValueError(f"Expected one {name} under {root}, found {len(matches)}")
    return matches[0]


WEIGHT_CHECKS = ("full", "parallel", "trusted")


def _check_cancelled(cancel: Event) -> None:
    if cancel.is_set():
        raise CancelledError()


def models(
    root: Path, times: dict | None = None, *, check: str = "full", cancel: Event | None = None
) -> dict[str, Path]:
    if check not in WEIGHT_CHECKS:
        raise ValueError(f"Unknown weight check: {check}")
    cancel = cancel or Event()
    manifest = _manifest(root, MODEL_MANIFEST)
    specs = json.loads(manifest.read_text())
    if "draft" not in specs:
        raise ValueError("DFlash-2 requires a compatible draft GGUF in Model Store")
    paths = {}
    for role, spec in WEIGHTS.items():
        if spec != specs.get(role):
            raise ValueError(f"Unexpected {role} revision or digest")
        file = manifest.parent / spec["filename"]
        if file.is_symlink() or not file.is_file() or file.stat().st_size != spec["size"]:
            raise ValueError(f"Wrong size: {file.name}")
        paths[role] = file

    times = times if times is not None else {}

    # Stop the sibling hash on failure without masking the original exception
    # with a CancelledError from an unrelated startup worker.
    failed = Event()

    def verify(role: str) -> None:
        file = paths[role]
        with measure(times, role + "_sha256"), file.open("rb") as stream:
            digest = hashlib.sha256()
            buf = memoryview(bytearray(COPY_BUFFER))
            while True:
                _check_cancelled(cancel)
                size = stream.readinto(buf)
                if not size:
                    break
                digest.update(buf[:size])
            if digest.hexdigest() != WEIGHTS[role]["sha256"]:
                raise ValueError(f"Corrupt {file.name}")

    times["weight_check"] = check
    if check == "trusted":
        print(
            f"TRUSTED {manifest}: skipping weight SHA-256. Size and GGUF metadata "
            "do not verify integrity.",
            flush=True,
        )
        times["weights_sha256"] = None
    else:
        with measure(times, "weights_sha256"):
            if check == "parallel":
                with ThreadPoolExecutor(max_workers=2) as pool:
                    jobs = [pool.submit(verify, role) for role in paths]
                    try:
                        for job in as_completed(jobs):
                            job.result()
                    except BaseException:
                        failed.set()
                        raise
            else:
                for role in paths:
                    verify(role)
    _check_cancelled(cancel)
    with measure(times, "gguf_metadata"):
        validate(paths)
    return paths


def node_bin(root: Path) -> Path:
    return root / f"node-{NODE}-linux-x64/bin"


def node_env(root: Path) -> dict[str, str]:
    return dict(os.environ, PATH=f"{node_bin(root)}:{os.defpath}:/usr/local/bin")


def locks() -> dict[str, str]:
    return {".": sha(ROOT / "package-lock.json")}


def _install_package(folder: Path, env: dict[str, str]) -> None:
    for name in ("package.json", "package-lock.json"):
        shutil.copy(ROOT / name, folder)
    subprocess.run(
        ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        cwd=folder,
        env=env,
        check=True,
        timeout=NPM_TIMEOUT,
    )


def _runtime_member(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    # The pinned production CLI executes JavaScript and transpiles extensions without
    # type checking. Keep executable sources, package metadata, docs and licenses.
    if member.isfile() and member.name.endswith((".d.ts", ".d.mts", ".d.cts", ".map")):
        return None
    return member


def _pack_dependencies(out: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with tarfile.open(out / NODE_FILE) as tf:
            tf.extractall(work, filter="data")
        env = dict(node_env(work), npm_config_cache=str(work / "cache"))
        # widget.js bundles xterm and its addon at developer build time.
        _install_package(work, env)
        with tarfile.open(
            out / "pi.part", "w:gz", compresslevel=2, format=tarfile.GNU_FORMAT
        ) as tf:
            tf.add(work / "node_modules", arcname="node_modules", filter=_runtime_member)
        (out / "pi.part").replace(out / "pi.tgz")


def prepare_runtime(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / RUNTIME_MANIFEST).unlink(missing_ok=True)
    for name, digest in ARCHIVES.items():
        base = (
            f"https://nodejs.org/dist/{NODE}"
            if name == NODE_FILE
            else f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}"
        )
        download(f"{base}/{name}", out / name, digest)
    for name, (_, base, digest, _) in SEARCH_TOOLS.items():
        download(f"{base}/{name}", out / name, digest)
    _pack_dependencies(out)
    write_json(
        out / RUNTIME_MANIFEST,
        {
            "locks": locks(),
            "files": {
                **ARCHIVES,
                **{name: spec[2] for name, spec in SEARCH_TOOLS.items()},
                "pi.tgz": sha(out / "pi.tgz"),
            },
        },
    )


class Runtime:
    """The pinned server archives and Pi can be unpacked independently."""

    def __init__(self, root: Path, dest: Path, times: dict, cancel: Event):
        manifest = _manifest(root, RUNTIME_MANIFEST)
        info = json.loads(manifest.read_text())
        expected = locks()
        legacy = {**expected, "agent/ui": sha(ROOT / "agent/ui/package-lock.json")}
        if info["locks"] not in (expected, legacy):
            raise ValueError("Runtime lock changed. Rebuild Runtime Store.")
        self.digests = {**ARCHIVES, "pi.tgz": info["files"]["pi.tgz"]}
        search_digests = {name: spec[2] for name, spec in SEARCH_TOOLS.items()}
        supplied = {name: info["files"][name] for name in search_digests if name in info["files"]}
        if supplied and supplied != search_digests:
            raise ValueError("Search tool manifest changed or is incomplete. Rebuild Runtime Store.")
        self.digests.update(supplied)
        self.has_search_tools = bool(supplied)
        self.source, self.dest = manifest.parent, dest
        self.times, self.cancel = times, cancel
        dest.mkdir(parents=True, exist_ok=False)

    def extract(self, name: str, phase: str, dest: Path) -> None:
        _check_cancelled(self.cancel)
        archive = self.source / name
        if archive.stat().st_size > 640 << 20:
            raise ValueError(f"Unexpected Runtime archive size: {name}")
        with measure(self.times, phase + "_read_verify"):
            data = archive.read_bytes()
            if hashlib.sha256(data).hexdigest() != self.digests[name]:
                raise ValueError(f"Runtime digest mismatch: {name}")
        _check_cancelled(self.cancel)
        with (
            measure(self.times, phase + "_extract"),
            tarfile.open(fileobj=io.BytesIO(data), copybufsize=1 << 20) as tf,
        ):
            if name == NODE_FILE:
                for member in tf:
                    if member.name == f"node-{NODE}-linux-x64/bin/node" and member.isfile():
                        tf.extract(member, dest, filter="data")
                        return
                raise ValueError("Missing Node binary")

            if name in SEARCH_TOOLS:
                binary, _, _, licenses = SEARCH_TOOLS[name]
                prefix = name.removesuffix(".tar.gz")
                for filename in (binary, *licenses):
                    member = tf.getmember(f"{prefix}/{filename}")
                    if not member.isfile():
                        raise ValueError(f"Invalid search tool archive member: {filename}")
                    data = tf.extractfile(member).read()
                    if filename == binary:
                        target = node_bin(dest) / binary
                    else:
                        target = dest / "search-tool-licenses" / binary / filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    target.chmod(0o755 if filename == binary else 0o644)
                return

            def members():
                for member in tf:
                    _check_cancelled(self.cancel)
                    if name != "pi.tgz" or (
                        member.name.split("/")[0] == "node_modules" and _runtime_member(member)
                    ):
                        yield member

            tf.extractall(dest, members=members(), filter="data")

    def unpack_agent(self) -> None:
        self.extract(NODE_FILE, "node", self.dest)
        if self.has_search_tools:
            for name, (binary, _, _, _) in SEARCH_TOOLS.items():
                self.extract(name, binary, self.dest)
        # Keep the user archive isolated from the pinned binaries, including link targets.
        with tempfile.TemporaryDirectory(dir=self.dest) as tmp:
            self.extract("pi.tgz", "pi", Path(tmp))
            modules = Path(tmp) / "node_modules"
            if modules.is_symlink() or not modules.is_dir():
                raise ValueError("Missing Pi dependencies")
            modules.rename(self.dest / "node_modules")

    def unpack_server(self) -> Path:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(
                    self.extract, name, "cuda" if name.startswith("cudart") else "llama", self.dest
                )
                for name in reversed(ARCHIVES)
                if name != NODE_FILE
            ]
            for job in as_completed(jobs):
                job.result()
        binary = self.dest / f"llama-{BUILD}" / "llama-server"
        if not binary.is_file():
            raise ValueError("Missing llama-server")
        return binary


def unpack_runtime(root: Path, dest: Path) -> Path:
    runtime = Runtime(root, dest, {}, Event())
    with ThreadPoolExecutor(max_workers=1) as pool:
        agent = pool.submit(runtime.unpack_agent)
        binary = runtime.unpack_server()
        agent.result()
    return binary
