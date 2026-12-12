import json

from forge import planfile


def test_typo_does_not_silently_lose_a_dependency(tmp_path):
    path = tmp_path / "work.json"
    path.write_text(json.dumps({"tasks": [{"key": "b", "depends": ["a"]}]}))
    error = planfile.read(path)
    assert isinstance(error, str) and "depends" in error


def test_broken_json_has_location(tmp_path):
    path = tmp_path / "work.json"
    path.write_text('{"tasks": [\n{},\n]}')
    error = planfile.read(path)
    assert isinstance(error, str)
    assert "line" in error.lower() and "column" in error.lower()
