import json

import pytest
from test_planfile import task, write

from forge import planfile


@pytest.mark.parametrize("level", ["task", "plan"])
def test_unknown_keys_cannot_create_or_assign(project, tmp_path, level):
    top = {"specs": "intro"} if level == "plan" else {}
    item = {"depends": ["a"]} if level == "task" else {}
    path = write(tmp_path, task("a"), task("b", **item), **top)
    r = planfile.apply(project, path, assign=True)
    assert not r.ok and not project.tracker.list()
    assert ("depends" if item else "specs") in r.message


@pytest.mark.parametrize("wrapper", ["prefix {}", "{} !", "```json\n{}\n```"])
def test_reject_embedded_document(project, tmp_path, wrapper):
    path = tmp_path / "input.json"
    path.write_text(wrapper.format(json.dumps({"tasks": [task("a")]})))
    r = planfile.apply(project, path)
    assert not r.ok and not project.tracker.list()
    assert "line" in r.message.lower() and "column" in r.message.lower()


def test_valid_design_survives(tmp_path):
    parsed = planfile.read(write(tmp_path, task("add", design="Keep it pure."), name="plan"))
    assert isinstance(parsed, tuple) and parsed[0][0]["design"] == "Keep it pure."
