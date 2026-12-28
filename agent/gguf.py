"""Small bounded GGUF v3 reader for Model Store preflight. Tensor data stays on disk."""

import hashlib
import struct
from pathlib import Path

MAX_READ_BYTES = 32 << 20
MAX_HEADER_BYTES = 256 << 20
MAX_TENSORS = 200_000
MAX_FIELDS = 10_000
MAX_ARRAY_LENGTH = 2_000_000
GGUF_STRING = 8
GGUF_ARRAY = 9

SCALARS = {
    0: "B",
    1: "b",
    2: "H",
    3: "h",
    4: "I",
    5: "i",
    6: "f",
    7: "?",
    10: "Q",
    11: "q",
    12: "d",
}


def metadata(path: Path) -> dict:
    with path.open("rb") as f:

        def read(n: int) -> bytes:
            if n > MAX_READ_BYTES or f.tell() + n > MAX_HEADER_BYTES:
                raise ValueError("GGUF metadata limit")
            raw = f.read(n)
            if len(raw) != n:
                raise ValueError("Truncated GGUF header")
            return raw

        def num(fmt: str):
            return struct.unpack("<" + fmt, read(struct.calcsize("<" + fmt)))[0]

        def string() -> bytes:
            return read(num("Q"))

        def scalar(kind: int):
            if kind == GGUF_STRING:
                return string()
            if kind not in SCALARS:
                raise ValueError("Unknown metadata type")
            return num(SCALARS[kind])

        def string_array_digest(count: int) -> bytes:
            # Compare large vocabularies without keeping the strings in memory.
            digest = hashlib.sha256()
            for _ in range(count):
                value = string()
                digest.update(struct.pack("<Q", len(value)))
                digest.update(value)
            return digest.digest()

        if read(4) != b"GGUF" or num("I") != 3:
            raise ValueError("Expected GGUF v3")
        tensors, fields = num("Q"), num("Q")
        if tensors > MAX_TENSORS or fields > MAX_FIELDS:
            raise ValueError("Excessive metadata")
        info = {}
        for _ in range(fields):
            key, kind = string().decode(), num("I")
            if kind != GGUF_ARRAY:
                info[key] = scalar(kind)
                continue
            elem, count = num("I"), num("Q")
            if count > MAX_ARRAY_LENGTH:
                raise ValueError("Excessive array")
            if key == "dflash.target_layers":
                info[key] = [scalar(elem) for _ in range(count)]
            elif elem == GGUF_STRING:
                info[key] = string_array_digest(count)
            else:
                read(count * struct.calcsize("<" + SCALARS[elem]))
        names = set()
        for _ in range(tensors):
            names.add(string().decode())
            dimensions = num("I")
            # Each dimension is uint64, followed by a uint32 type and a uint64 offset.
            read(8 * dimensions + 12)
        info["selector"] = "selector_hidden.weight" in names
        return info


def validate(paths: dict[str, Path]) -> None:
    target = metadata(paths["model"])
    if (
        target.get("general.file_type") != 14
        or target.get("general.architecture") != b"muse-glimmer"
    ):
        raise ValueError("Expected GGUF Muse Glimmer INT4 Q4_K (file_type 14)")
    draft = metadata(paths["draft"])
    arch = target["general.architecture"].decode()
    layers = draft.get("dflash.target_layers", [])
    if (
        draft.get("general.architecture") != b"dflash"
        or not draft["selector"]
        or not layers
        or min(layers) < 0
        or max(layers) > target[arch + ".block_count"]
        or draft["dflash.embedding_length"] != target[arch + ".embedding_length"]
        or draft["tokenizer.ggml.tokens"] != target["tokenizer.ggml.tokens"]
        or draft.get("dflash.block_size") != 16
    ):
        raise ValueError(
            "Incompatible DFlash-2 GGUF: check selector, block size, layers, dimensions and vocabulary"
        )
