"""Unseen follow-up tests. Only the matching function is copied to the grader."""


def test_look():
    from forge.speccheck import look_items

    assert look_items("9) LOOK: Check hue\n10. lookup(x) returns 2\n11. LoOk: Check alignment") == [
        "9. Check hue",
        "11. Check alignment",
    ]


def test_warnings(project, tmp_path):
    import json

    from forge import planfile

    path = tmp_path / "other.json"
    item = dict(
        key="move",
        title="Move",
        description="Move. Supported: integers.",
        tier="standard",
        acceptance="unstructured",
    )
    path.write_text(json.dumps({"tasks": [item]}))
    result = planfile.apply(project, path, dry_run=True)
    assert not result.ok and "bd update" not in result.message
    assert not project.tracker.list()


def test_deferred(project, tmp_path):
    from test_planfile import task, write

    from forge import planfile
    from forge.beads import Update

    path = write(tmp_path, task("a"), task("b"))
    created = planfile.apply(project, path).data["created"]
    for k, status in [("a", "blocked"), ("b", "deferred")]:
        project.tracker.update(created[k], Update(status=status))
    assert planfile.apply(project, path).data["created"] == {}


def test_mixed_list(project, tmp_path):
    from test_planfile import task, write

    from forge import planfile, speccheck

    path = write(
        tmp_path, task("move", acceptance=["1. move(1) is 2", "move(2) is 3", "LOOK: check colors"])
    )
    result = planfile.apply(project, path)
    if result.ok:
        (b,) = project.tracker.list()
        assert speccheck.count_criteria(b.acceptance) == 3
        assert speccheck.look_items(b.acceptance) == ["3. check colors"]
    else:
        assert not project.tracker.list()


def test_encoding(project, tmp_path):
    from forge import planfile

    path = tmp_path / "invalid.json"
    path.write_bytes(b'{"tasks": ["\xfe"]}')
    result = planfile.apply(project, path, dry_run=True)
    assert not result.ok and path.name in result.message and not project.tracker.list()


def test_ack(project):
    from forge import ui
    from forge.beads import Update

    b = project.tracker.create("Algorithm", acceptance="1. double(2) is 4")
    project.tracker.update(b.id, Update(status="closed", add_labels=("loop:accept",)))
    assert ui.act(project, "seen", {"bead": b.id}).ok
    assert project.tracker.show(b.id).loop != "accept"


def test_mixed():
    from forge.speccheck import cites_look

    text = "1. LOOK: font\n2. saves a copy\n3. LOOK: colors"
    assert not cites_look("criteria 1 through 3", text)
    assert cites_look("criteria 1 and 3", text)
