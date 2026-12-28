"""Private state sync. Only the short-lived API worker receives the Secret."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FILE = "state.bin"  # keep Kaggle from unpacking a .zip


def sync(ref, folder, version=None):
    if not re.fullmatch(r"[a-z0-9_-]+/[a-z0-9][a-z0-9-]{5,49}", ref):
        raise ValueError("Expected your own owner/dataset-slug")
    from kaggle_secrets import UserSecretsClient

    token = UserSecretsClient().get_secret("KAGGLE_API_TOKEN")
    if not token:
        raise ValueError("Attach the KAGGLE_API_TOKEN Secret")
    folder = folder.resolve()
    with tempfile.TemporaryDirectory() as home:
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), ref, str(folder)],
            check=False,
            input=json.dumps([token, version]),
            text=True,
            timeout=360,
            cwd=home,
            env={"HOME": home, "PATH": os.defpath},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    if result.returncode:
        raise RuntimeError(
            "State sync failed. Check kaggle 2.x, Internet, Secret, owner, "
            "privacy and version. Local state retained."
        )
    return int((folder / "version").read_text())


def current(api, ref):
    from kagglesdk.datasets.types.dataset_api_service import ApiGetDatasetRequest
    from requests import HTTPError

    req = ApiGetDatasetRequest()
    req.owner_slug, req.dataset_slug = ref.split("/")
    try:
        with api.build_kaggle_client() as client:
            info = client.datasets.dataset_api_client.get_dataset(req)
    except HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            return 0
        raise
    if info.ref != ref or info.is_private is not True or info.current_version_number < 1:
        raise ValueError("Not a private ready dataset")
    return info.current_version_number


def download(api, ref, version, folder):
    api.dataset_download_file(
        f"{ref}/{version}", FILE, path=str(folder), force=True, quiet=True, unzip=True
    )
    file = folder / FILE
    if not file.is_file() or file.stat().st_size > 132 << 20:
        raise ValueError("Invalid state file")
    return file


def transfer(api, ref, folder, expected):
    owner, slug = ref.split("/")
    if api.get_config_value(api.CONFIG_NAME_USER) != owner:
        raise ValueError("Use your own dataset")
    version = current(api, ref)
    if expected is None:
        if version:
            download(api, ref, version, folder)
        return version
    if version == expected + 1:
        # A previous FINISH may have timed out after Kaggle accepted the upload.
        with tempfile.TemporaryDirectory() as tmp:
            saved = download(api, ref, version, Path(tmp))
            if digest(saved) == digest(folder / FILE):
                return version
    if version != expected:
        raise ValueError("Remote state changed")
    with tempfile.TemporaryDirectory() as tmp:
        upload = Path(tmp)
        shutil.copyfile(folder / FILE, upload / FILE)
        (upload / "dataset-metadata.json").write_text(
            json.dumps(
                {
                    "id": ref,
                    "title": slug,
                    "licenses": [{"name": "other"}],
                }
            )
        )
        if version:
            result = api.dataset_create_version(tmp, "Pi state", quiet=True, convert_to_csv=False)
        else:
            result = api.dataset_create_new(tmp, public=False, quiet=True, convert_to_csv=False)
        if result.status.lower() != "ok":
            raise RuntimeError("Upload rejected")
    for _ in range(30):
        time.sleep(4)
        if api.dataset_status(ref) == "ready" and current(api, ref) == version + 1:
            with tempfile.TemporaryDirectory() as tmp:
                saved = download(api, ref, version + 1, Path(tmp))
                if digest(saved) != digest(folder / FILE):
                    raise ValueError("State read-back mismatch")
            return version + 1
    raise TimeoutError("State version not confirmed")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


if __name__ == "__main__":
    token, expected = json.load(sys.stdin)
    os.environ["KAGGLE_API_TOKEN"] = token
    from kaggle import api

    folder = Path(sys.argv[2])
    version = transfer(api, sys.argv[1], folder, expected)
    (folder / "version").write_text(str(version))
