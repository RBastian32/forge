"""forge plan apply: a file that is not UTF-8 text ends in a traceback.

`planfile.read` catches only OSError around `path.read_text()`. A plan saved
as UTF-16 (an editor on Windows) raises UnicodeDecodeError, which neither
`apply`, `actions.safe` nor `cli.main` catches.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge import cli


def test_a_file_in_another_encoding_is_refused_in_plain_words(
    fake_bd: Path,
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "plan.json"
    path.write_bytes(json.dumps({"tasks": []}).encode("utf-16"))
    monkeypatch.chdir(repo)
    code = cli.main(["plan", "apply", str(path)])  # raises UnicodeDecodeError
    assert code != 0 and "plan.json" in capsys.readouterr().err
