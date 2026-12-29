"""Offline operator command and profile-local approval check for Copilot images."""

import argparse
import json
import os
from pathlib import Path
import stat
import tempfile
from urllib.parse import urlsplit


# Hermes leaves *.tmp out of both clone-all and profile export. Also bind the
# contents to the directory, so an ordinary filesystem copy cannot confer approval.
APPROVAL_FILE = ".copilot-bridge-image-approval.tmp"
MAX_APPROVAL_BYTES = 32768


def bridge_endpoint(base_url):
    endpoint = (base_url or "").rstrip("/")
    parsed = urlsplit(endpoint)
    netloc = {"127.0.0.1": "127.0.0.1", "::1": "[::1]"}.get(parsed.hostname or "")
    port = parsed.port
    if netloc and port is not None:
        netloc += f":{port}"
    if (parsed.scheme not in {"http", "https"} or not netloc or port == 0
            or endpoint != f"{parsed.scheme}://{netloc}/v1"):
        raise ValueError("invalid loopback bridge URL")
    return endpoint


def _profile_binding(home, endpoint):
    home = home.resolve(strict=True)
    identity = home.stat()
    if not stat.S_ISDIR(identity.st_mode) or not identity.st_ino:
        raise ValueError("no usable profile directory identity")
    record = [endpoint, os.path.normcase(str(home)), identity.st_dev, identity.st_ino]
    encoded = json.dumps(record).encode("ascii")
    if len(encoded) > MAX_APPROVAL_BYTES:
        raise ValueError("profile path is too long for the approval record")
    return home / APPROVAL_FILE, encoded


def approved_endpoint(home):
    try:
        home = home.resolve(strict=True)
        path = home / APPROVAL_FILE
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open("rb") as file:
            raw = file.read(MAX_APPROVAL_BYTES + 1)
        if len(raw) > MAX_APPROVAL_BYTES:
            return None
        record = json.loads(raw)
        if not isinstance(record, list) or len(record) != 4 or not isinstance(record[0], str):
            return None
        endpoint = record[0]
        if bridge_endpoint(endpoint) == endpoint and _profile_binding(home, endpoint)[1] == raw:
            return endpoint
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def main():
    parser = argparse.ArgumentParser(description="Approve a potentially shared local Copilot image listener.")
    parser.add_argument("action", choices=["approve"])
    parser.add_argument("profile_home", type=Path, help="absolute path to the approving Hermes profile")
    parser.add_argument("endpoint", help="exact registered loopback API URL ending in /v1")
    args = parser.parse_args()
    home = args.profile_home.expanduser()
    try:
        if bridge_endpoint(args.endpoint) != args.endpoint:
            raise ValueError("trailing slash")
    except ValueError:
        parser.error("Enter a literal http(s)://127.0.0.1[:port]/v1 or http(s)://[::1][:port]/v1 URL.")
    if not home.is_absolute() or not (home / "config.yaml").is_file():
        parser.error("Choose the absolute path of an existing Hermes profile with a local config.yaml.")
    try:
        path, record = _profile_binding(home, args.endpoint)
        # Never follow an existing receipt symlink or expose a partially written approval.
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".copilot-image-", suffix=".tmp") as staging:
            temp = Path(staging) / "approval"
            temp.write_bytes(record)
            temp.replace(path)
    except (OSError, RuntimeError, ValueError):
        parser.error("Could not bind approval to the selected profile directory.")
    print(f"Approved {args.endpoint} for Copilot images in {path.parent}.")


if __name__ == "__main__":
    main()