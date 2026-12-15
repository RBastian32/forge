"""Build the local macOS app or a signed code-only update for an existing runtime."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import plistlib
import re
import runpy
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import urllib.parse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src/forge"
# Read the source being bundled even if another Forge is installed.
VERSION = runpy.run_path(str(SRC / "__init__.py"))["__version__"]


def run(*args: str | Path) -> None:
    subprocess.run(args, check=True)


def prepare(keys: Path) -> Path:
    keys.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = keys / "private.pem"
    public = keys / "public.pem"
    if not private.exists():
        if public.exists():
            raise ValueError("The signing key is missing")
        private.touch(mode=0o600, exist_ok=False)
        run("/usr/bin/openssl", "genrsa", "-out", private, "3072")
    run("/usr/bin/openssl", "rsa", "-in", private, "-pubout", "-out", public)
    return public


def update(keys: Path, seq: int, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("version.json", json.dumps(dict(version=VERSION, sequence=seq, runtime=1)))
        for p in sorted(SRC.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith("."):
                z.write(p, p.relative_to(SRC.parent))
    signature = subprocess.check_output(
        ["/usr/bin/openssl", "dgst", "-sha256", "-sign", keys / "private.pem"],
        input=data.getvalue(),
    )
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        path = Path(tmp) / "update"
        path.write_bytes(base64.b64encode(signature) + b"\n" + data.getvalue())
        path.replace(output / "forge.update")


def app_icon(resources: Path, work: Path) -> None:
    """Package the existing web icon at standard Mac resolutions."""
    markup = (SRC / "data/ui.html").read_text()
    match = re.search(r'data:image/svg\+xml,([^"]+)', markup)
    if not match:
        raise ValueError("Missing Forge icon")
    svg = work / "app.svg"
    svg.write_text(
        urllib.parse.unquote(match[1]).replace("<svg ", "<svg width='1024' height='1024' ", 1)
    )
    source = work / "base.png"
    icons = work / "Forge.iconset"
    icons.mkdir()
    subprocess.check_output(["sips", "-s", "format", "png", svg, "--out", source])
    for size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            suffix = "@2x" if scale == 2 else ""
            png = icons / f"icon_{size}x{size}{suffix}.png"
            subprocess.check_output(["sips", "-Z", str(size * scale), source, "--out", png])
    run("iconutil", "-c", "icns", icons, "-o", resources / "Forge.icns")


def bundle_info(seq: int) -> dict[str, object]:
    """Keep the numeric Mac version and update sequence separate from the full release."""
    return dict(
        CFBundleIconFile="Forge.icns",
        CFBundleIdentifier="local.forge.desktop",
        CFBundleName="Forge",
        CFBundleDisplayName="Forge",
        CFBundleExecutable="Forge",
        CFBundlePackageType="APPL",
        CFBundleShortVersionString=VERSION.split("rc")[0],
        ForgeVersion=VERSION,
        CFBundleVersion=str(seq),
        NSHighResolutionCapable=True,
        NSAppTransportSecurity=dict(NSAllowsLocalNetworking=True),
    )


def build(public: Path, seq: int, feed: str) -> None:
    if feed and not feed.startswith("https://"):
        raise ValueError("Use an HTTPS update URL")
    python = Path(sys.base_prefix)
    if not (python / "bin/python3").is_file() or "cpython-" not in python.name:
        raise ValueError("Use a managed uv Python runtime")
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    source = Path(sysconfig.get_path("purelib"))
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as tmp:
        app = Path(tmp) / "Forge.app"
        contents = app / "Contents"
        mac = contents / "MacOS"
        mac.mkdir(parents=True)
        resources = contents / "Resources"
        runtime = resources / "runtime"
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
        shutil.copytree(python, runtime, symlinks=True, ignore=ignore)
        packages = runtime / "lib" / version / "site-packages"
        for child in packages.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        for name in ("playwright", "greenlet", "PIL", "typing_extensions.py"):
            if (source / name).is_dir():
                shutil.copytree(source / name, packages / name, ignore=ignore)
            else:
                shutil.copy2(source / name, packages / name)
            for meta in source.glob(
                ("pillow" if name == "PIL" else Path(name).stem) + "-*.dist-info"
            ):
                shutil.copytree(meta, packages / meta.name, ignore=ignore)
        shutil.copytree(SRC, packages / "forge", ignore=ignore)
        shutil.copy2(SRC / "desktop_update.py", resources)
        shutil.copy2(public, resources)
        (resources / "channel.json").write_text(
            json.dumps(
                dict(
                    sequence=seq, feed=feed, id=hashlib.sha256(public.read_bytes()).hexdigest()[:20]
                )
            )
        )
        shim = runtime / "bin/forge"
        shim.write_text('#!/bin/sh\nexec "$(dirname "$0")/python3" -I -m forge "$@"\n')
        shim.chmod(0o755)
        app_icon(resources, Path(tmp))
        info = bundle_info(seq)
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        run("/usr/bin/swiftc", "-O", ROOT / "scripts/Forge.swift", "-o", mac / "Forge")
        run("/usr/bin/codesign", "--force", "--sign", "-", app)
        run("/usr/bin/codesign", "--verify", app)
        run(runtime / "bin/python3", "-IBc", "import forge.ui,PIL.Image,playwright.sync_api")
        target = dist / "Forge.app"
        if target.exists():
            if not (target / "Contents/Resources/channel.json").is_file():
                raise ValueError("Refusing to replace an unknown application")
            shutil.rmtree(target)
        app.rename(target)
        print(target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-dir", type=Path, default=Path.home() / ".forge/desktop-signing")
    parser.add_argument("--sequence", type=int, default=int(time.time()))
    parser.add_argument("--update", type=Path)
    parser.add_argument("--feed", default="")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("Build this app on macOS.")
    os.umask(0o022)
    public = prepare(args.key_dir)
    if args.update:
        update(args.key_dir, args.sequence, args.update)
    else:
        build(public, args.sequence, args.feed)


if __name__ == "__main__":
    main()
