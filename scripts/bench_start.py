"""One local CPU sample with a real Runtime Store and sparse SHA-256 inputs.

Choose the checkout under test with PYTHONPATH. Always run on a filesystem
that supports sparse files. No fake Model Store is published or accepted.
"""

import argparse
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from agent import pi, stores


def sample(runtime: Path, serial: bool) -> dict:
    times = {}
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        files = []
        for spec in stores.WEIGHTS.values():
            path = root / spec["filename"]
            with path.open("wb") as file:
                file.truncate(spec["size"])
            files.append(path)

        def hashes():
            start = perf_counter()
            times["digests"] = [stores.sha(path) for path in files]
            times["sha256"] = round(perf_counter() - start, 3)

        with ThreadPoolExecutor(max_workers=1) as pool:
            wall = perf_counter()
            if serial:
                hashes()
            else:
                job = pool.submit(hashes)
            start = perf_counter()
            stores.unpack_runtime(runtime, root / "rt")
            times["runtime"] = round(perf_counter() - start, 3)
            if not serial:
                job.result()
            times["wall"] = round(perf_counter() - wall, 3)
        start = perf_counter()
        pi.preflight(*pi.configure(root / "rt", root / "probe", 1))
        times["pi"] = round(perf_counter() - start, 3)
    return times


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--serial", action="store_true", help="use the 2.0 startup order")
    args = parser.parse_args()
    print(json.dumps(sample(args.runtime, args.serial)))
