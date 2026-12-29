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
        offset = 0

        def read(n: int) -> bytes:
            nonlocal offset
            offset += n
            if n > MAX_READ_BYTES or offset > MAX_HEADER_BYTES:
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
            if elem not in SCALARS and elem != GGUF_STRING:
                raise ValueError(f"Unsupported GGUF array type {elem} for {key}")
            if key == "dflash.target_layers":
                if elem not in (0, 1, 2, 3, 4, 5, 10, 11):
                    raise ValueError("Expected integer DFlash target layers")
                info[key] = [scalar(elem) for _ in range(count)]
            elif elem == GGUF_STRING:
                info[key] = string_array_digest(count)
            else:
                read(count * struct.calcsize("<" + SCALARS[elem]))
        selector = False
        for _ in range(tensors):
            selector |= string().decode() == "selector_hidden.weight"
            dimensions = num("I")
            # Each dimension is uint64, followed by a uint32 type and a uint64 offset.
            read(8 * dimensions + 12)
        info["selector"] = selector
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
        or not draft.get("selector")
        or not isinstance(layers, list)
        or not layers
        or not isinstance(target.get(arch + ".block_count"), int)
        or not isinstance(target.get(arch + ".embedding_length"), int)
        or not isinstance(target.get("tokenizer.ggml.tokens"), bytes)
        or min(layers) < 0
        or max(layers) > target[arch + ".block_count"]
        or draft.get("dflash.embedding_length") != target[arch + ".embedding_length"]
        or draft.get("tokenizer.ggml.tokens") != target["tokenizer.ggml.tokens"]
        or draft.get("dflash.block_size") != 16
    ):
        raise ValueError(
            "Incompatible DFlash-2 GGUF: check selector, block size, layers, dimensions and vocabulary"
        )
