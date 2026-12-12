"""Mac bootstrap. Only signed, forward-moving Forge code updates can replace the UI."""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

LIMIT = 16 * 1024 * 1024


def current(root: Path) -> Path | None:
    pointer = root / "active"
    if pointer.is_file():
        edition = root / str(int(pointer.read_text()))
        if (edition / "forge" / "__init__.py").is_file():
            return edition
    return None


def install(bundle: Path, key: Path, root: Path, floor: int = 0) -> Path:
    if bundle.stat().st_size > LIMIT:
        raise ValueError("Oversized update")
    signature, _, payload = bundle.read_bytes().partition(b"\n")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        sig = Path(tmp) / "signature"
        sig.write_bytes(base64.b64decode(signature, validate=True))
        result = subprocess.run(
            ["/usr/bin/openssl", "dgst", "-sha256", "-verify", str(key), "-signature", str(sig)],
            input=payload,
            capture_output=True,
            timeout=10,
        )
        if result.returncode:
            raise ValueError("Incorrect update signature")
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            manifest = json.loads(archive.read("version.json"))
            seq = int(manifest["sequence"])
            prior = current(root)
            if manifest["runtime"] != 1 or seq <= max(floor, int(prior.name) if prior else 0):
                raise ValueError("Outdated or incompatible update")
            destination = root / str(seq)
            staging = Path(tmp) / "code"
            if sum(info.file_size for info in archive.infolist()) > LIMIT * 3:
                raise ValueError("Oversized code")
            for member in archive.namelist():
                if member == "version.json":
                    continue
                if not member.startswith("forge/") or ".." in Path(member).parts:
                    raise ValueError("Invalid archive path")
                archive.extract(member, staging)
            if (
                not (staging / "forge/ui.py").is_file()
                or not (staging / "forge/__init__.py").is_file()
            ):
                raise ValueError("Incomplete update")
            if destination.exists():
                shutil.rmtree(destination)
            staging.rename(destination)
            pointer = Path(tmp) / "active"
            pointer.write_text(str(seq))
            pointer.replace(root / "active")
            return destination


def runtime(source: Path, root: Path, build: int, edition: Path | None) -> Path:
    """Give the app and workers the same interpreter, outside the sealed bundle."""
    upgrade = edition is not None and int(edition.name) > build
    name = f"{build}-{edition.name}" if edition and upgrade else str(build)
    target = root / name
    if not target.exists():
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp) / "runtime"
            shutil.copytree(source, stage, symlinks=True)
            if edition and upgrade:
                (package,) = stage.glob("lib/python*/site-packages/forge")
                shutil.rmtree(package)
                shutil.copytree(edition / "forge", package)
            stage.rename(target)
    return target


def bootstrap() -> None:
    import fcntl

    settings = Path(__file__).resolve().parent
    config = json.loads((settings / "channel.json").read_text())
    base = Path.home() / "Library/Application Support/Forge/updates"
    base.mkdir(parents=True, exist_ok=True)
    root = base / config["id"]
    with (base / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        bundle = base / "forge.update"
        floor = int(config["sequence"])
        if bundle.is_file():
            try:
                install(bundle, settings / "public.pem", root, floor)
                bundle.unlink()
            except Exception as exc:
                print(f"Forge skipped local update: {exc}", file=sys.stderr)
        try:
            if config["feed"]:
                with urllib.request.urlopen(config["feed"], timeout=4) as response:
                    payload = response.read(LIMIT + 1)
                if len(payload) > LIMIT:
                    raise ValueError("Oversized download")
                with tempfile.TemporaryDirectory(dir=base) as temp:
                    download = Path(temp) / "download"
                    download.write_bytes(payload)
                    install(download, settings / "public.pem", root, floor)
        except Exception as exc:  # Preserve the last good launch when offline.
            print(f"Forge skipped update: {exc}", file=sys.stderr)
        active = runtime(settings / "runtime", root / "runtimes", floor, current(root))
    python = str(active / "bin/python3")
    os.environ["FORGE_DESKTOP"] = "1"
    os.environ["PATH"] = os.pathsep.join(
        [
            str(active / "bin"),
            str(Path.home() / ".local/bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            os.environ["PATH"],
        ]
    )
    os.chdir(Path.home())
    os.execv(python, [python, "-I", "-m", "forge", "app", "--no-open", "--port", "0"])


if __name__ == "__main__":
    bootstrap()
