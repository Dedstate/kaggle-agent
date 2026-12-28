"""Small bounded GGUF v3 reader for Model Store preflight. Tensor data stays on disk."""

import hashlib
import struct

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


def metadata(path):
    with path.open("rb") as f:

        def read(n):
            if n > 32 << 20 or f.tell() + n > 256 << 20:
                raise ValueError("GGUF metadata limit")
            raw = f.read(n)
            if len(raw) != n:
                raise ValueError("Truncated GGUF header")
            return raw

        def num(fmt):
            return struct.unpack("<" + fmt, read(struct.calcsize("<" + fmt)))[0]

        def string():
            return read(num("Q"))

        def scalar(kind):
            if kind == 8:
                return string()
            if kind not in SCALARS:
                raise ValueError("Unknown metadata type")
            return num(SCALARS[kind])

        if read(4) != b"GGUF" or num("I") != 3:
            raise ValueError("Expected GGUF v3")
        tensors, fields = num("Q"), num("Q")
        if tensors > 200000 or fields > 10000:
            raise ValueError("Excessive metadata")
        info = {}
        for _ in range(fields):
            key, kind = string().decode(), num("I")
            if kind != 9:
                info[key] = scalar(kind)
                continue
            elem, count = num("I"), num("Q")
            if count > 2000000:
                raise ValueError("Excessive array")
            if key == "dflash.target_layers":
                info[key] = [scalar(elem) for _ in range(count)]
            elif elem == 8:
                h = hashlib.sha256()
                for _ in range(count):
                    value = string()
                    h.update(struct.pack("<Q", len(value)))
                    h.update(value)
                info[key] = h.digest()
            else:
                read(count * struct.calcsize("<" + SCALARS[elem]))
        names = set()
        for _ in range(tensors):
            names.add(string().decode())
            read(8 * num("I") + 12)
        info["selector"] = "selector_hidden.weight" in names
        return info


def validate(paths):
    target = metadata(paths["model"])
    if (
        target.get("general.file_type") != 14
        or target.get("general.architecture") != b"muse-glimmer"
    ):
        raise ValueError("Expected GGUF Muse Glimmer INT4 Q4_K (file_type 14)")
    if "draft" not in paths:
        return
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
