import json
import subprocess
import sys
from pathlib import Path


def test_prompt_pilot_without_cli_or_provider(tmp_path):
    tmp_path = tmp_path / "empty"
    tmp_path.mkdir()
    script = Path(__file__).resolve().parents[1] / "scripts" / "coder_pilot.py"
    proc = subprocess.run(
        [sys.executable, str(script)], cwd=tmp_path, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["cases"] == 30
    assert 0 < data["minimal_bytes"] < data["standard_bytes"]
    assert data["replay"] is None and not list(tmp_path.iterdir())
