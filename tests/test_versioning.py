"""Release metadata for source installs, wheels, desktop builds and Git."""

from __future__ import annotations

import io
import json
import re
import tomllib
import zipfile
from pathlib import Path

import forge
from forge import cli
from forge.setup.update import _version
from scripts import build_desktop

ROOT = Path(__file__).resolve().parents[1]


def test_git_release_has_a_changelog_entry_and_cli_version(capsys):
    import pytest

    assert re.fullmatch(r"\d+\.\d+\.\d+(?:rc[1-9]\d*)?", forge.__version__)
    tag = "v" + forge.__version__.replace("rc", "-rc.")
    assert f"## {tag} " in (ROOT / "CHANGELOG.md").read_text()
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"forge {forge.__version__}"


def test_wheel_version_comes_from_the_same_source_as_the_cli():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "version" in project["project"]["dynamic"]
    assert project["tool"]["hatch"]["version"]["path"] == "src/forge/__init__.py"
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = next(package for package in packages if package["name"] == "forge")
    # uv can omit dynamically discovered versions from the editable record.
    assert locked.get("version", forge.__version__) == forge.__version__


def test_candidate_ordering_for_project_update_stamps():
    versions = ["0.1.0", "0.2.0rc1", "0.2.0rc2", "0.2.0rc10", "0.2.0", "0.2.1rc1"]
    keys = [_version(version) for version in versions]
    assert all(a < b for a, b in zip(keys, keys[1:], strict=False))


def test_desktop_release_identifies_candidate_and_preserves_update_sequence(tmp_path, monkeypatch):
    info = build_desktop.bundle_info(73)
    assert info["CFBundleShortVersionString"] == forge.__version__.split("rc")[0]
    assert info["ForgeVersion"] == forge.__version__
    assert info["CFBundleVersion"] == "73"
    monkeypatch.setattr(build_desktop.subprocess, "check_output", lambda *a, **kw: b"mock")
    build_desktop.update(tmp_path, 73, tmp_path)
    _, payload = (tmp_path / "forge.update").read_bytes().split(b"\n", 1)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert json.loads(archive.read("version.json")) == {
            "version": forge.__version__,
            "sequence": 73,
            "runtime": 1,
        }
