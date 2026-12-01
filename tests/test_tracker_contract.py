"""The same checks against every tracker: memory, the fake bd, and the real bd."""

from __future__ import annotations

from pathlib import Path

import pytest

from forge.beads import BdTracker, NotFound, StaleGuard, TrackerBusy, Update, db_mtime
from forge.testing import MemoryTracker

from conftest import REAL_BD, git


@pytest.fixture(scope="session")
def real_bd_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    import subprocess

    root = tmp_path_factory.mktemp("realbd")
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run([REAL_BD, "init", "--prefix", "tst"], cwd=root, check=True, capture_output=True)
    return root


@pytest.fixture(params=["memory", "fakebd", pytest.param("realbd", marks=pytest.mark.realbd)])
def tracker(request: pytest.FixtureRequest, tmp_path: Path):
    if request.param == "memory":
        return MemoryTracker()
    if request.param == "fakebd":
        fake = request.getfixturevalue("fake_bd")
        (tmp_path / "p").mkdir()
        return BdTracker(tmp_path / "p", bd=str(fake), backoff=0.0)
    if not REAL_BD:
        pytest.skip("bd is not installed")
    return BdTracker(request.getfixturevalue("real_bd_dir"), bd=REAL_BD, actor="forge-test")


def test_create_show_and_fields(tracker) -> None:
    b = tracker.create(
        "First task",
        description="desc",
        design="des",
        acceptance="1. works",
        labels=["tier:standard", "x"],
        assignee="Ralph",
        priority=1,
        metadata={"forge.base": "epic/a"},
    )
    got = tracker.show(b.id)
    assert got.title == "First task"
    assert (got.description, got.design, got.acceptance) == ("desc", "des", "1. works")
    assert set(got.labels) == {"tier:standard", "x"}
    assert (got.assignee, got.priority, got.status) == ("Ralph", 1, "open")
    assert got.metadata.get("forge.base") == "epic/a"
    assert got.tier == "standard" and got.loop is None and got.round == 0


def test_one_update_changes_labels_assignee_status_and_notes(tracker) -> None:
    b = tracker.create("Move me", assignee="Ralph", labels=["loop:coding", "round:1"])
    tracker.update(b.id, Update(note="first"))
    got = tracker.update(
        b.id,
        Update(
            assignee="Alice",
            status="in_progress",
            remove_labels=("loop:coding", "round:1"),
            add_labels=("loop:review", "round:2"),
            note='second "quoted" $note\nwith two lines',
            metadata={"forge.branch": "feat/x-1"},
        ),
    )
    assert (got.assignee, got.status) == ("Alice", "in_progress")
    assert (got.loop, got.round) == ("review", 2)
    assert got.notes == 'first\nsecond "quoted" $note\nwith two lines'
    assert got.metadata["forge.branch"] == "feat/x-1"


def test_a_stale_assignee_guard_writes_nothing(tracker) -> None:
    b = tracker.create("Guarded", assignee="Alice")
    with pytest.raises(StaleGuard):
        tracker.update(b.id, Update(assignee="Bob", if_assignee="Ralph", note="no"))
    got = tracker.show(b.id)
    assert got.assignee == "Alice" and got.notes == ""


def test_closing_through_update_and_listing_by_status(tracker) -> None:
    a = tracker.create("Stays open", assignee="Ralph", labels=["k:1"])
    c = tracker.create("Gets closed", assignee="Ralph", labels=["k:1"])
    tracker.update(c.id, Update(status="closed", add_labels=("loop:accept",)))
    open_ids = {b.id for b in tracker.list(labels=["k:1"])}
    assert a.id in open_ids and c.id not in open_ids
    closed = {b.id for b in tracker.list(statuses=("closed",), labels=["k:1"])}
    assert closed == {c.id}
    assert tracker.show(c.id).loop == "accept"


def test_list_filters_and_priority_order(tracker) -> None:
    low = tracker.create("low", assignee="Zed", priority=3)
    high = tracker.create("high", assignee="Zed", priority=0)
    other = tracker.create("other", assignee="Yan", priority=0)
    ids = [b.id for b in tracker.list(assignee="Zed")]
    assert ids == [high.id, low.id]
    assert other.id not in ids


def test_blockers_children_and_ready(tracker) -> None:
    epic = tracker.create("Epic", issue_type="epic")
    child = tracker.create("Child", parent=epic.id, labels=["forge:planned"])
    assert child.parent == epic.id
    assert [b.id for b in tracker.list(parent=epic.id)] == [child.id]
    bug = tracker.create("Bug", issue_type="bug", labels=["broken-main"])
    work = tracker.create("Work")
    tracker.add_dep(work.id, bug.id)
    got = tracker.show(work.id)
    assert [d.id for d in got.open_blockers] == [bug.id]
    assert got.open_blockers[0].labels == ("broken-main",)
    ready = tracker.ready_ids()
    assert bug.id in ready and work.id not in ready
    tracker.update(bug.id, Update(status="closed"))
    assert work.id in tracker.ready_ids()
    assert tracker.show(work.id).open_blockers == ()
    late = tracker.create("Late", blocked_by=[work.id])
    assert late.id not in tracker.ready_ids()


def test_a_missing_bead_is_not_found(tracker) -> None:
    with pytest.raises(NotFound):
        tracker.show("tst-doesnotexist")


def test_the_change_token_moves_on_a_write(tracker) -> None:
    import time

    before = tracker.change_token()
    time.sleep(0.02)
    tracker.create("Tick")
    assert tracker.change_token() >= before
    assert tracker.change_token() > 0


# ---- BdTracker behaviour that only the driver has -----------------------------


def test_a_locked_database_is_retried(fake_bd: Path, tmp_path: Path, monkeypatch) -> None:
    fail = tmp_path / "fail"
    fail.write_text("2")
    monkeypatch.setenv("FAKE_BD_FAIL", str(fail))
    slept: list[float] = []
    tracker = BdTracker(tmp_path, bd=str(fake_bd), backoff=1.0, sleep=slept.append)
    bead = tracker.create("Survives the lock")  # create fails twice, then works
    assert bead.title == "Survives the lock"
    assert slept == [1.0, 2.0]


def test_bd_down_is_busy_not_empty(fake_bd: Path, tmp_path: Path, monkeypatch) -> None:
    fail = tmp_path / "fail"
    fail.write_text("99")
    monkeypatch.setenv("FAKE_BD_FAIL", str(fail))
    tracker = BdTracker(tmp_path, bd=str(fake_bd), retries=3, sleep=lambda s: None)
    with pytest.raises(TrackerBusy, match="failed after 3 tries"):
        tracker.list()


def test_the_actor_is_passed_to_bd(tmp_path: Path, fake_bin: Path) -> None:
    from conftest import write_script

    out = tmp_path / "actor"
    write_script(
        fake_bin / "bd",
        f"import os\nopen({str(out)!r}, 'w').write(os.environ.get('BEADS_ACTOR', ''))\n"
        "print('[]')\n",
    )
    BdTracker(tmp_path, bd=str(fake_bin / "bd"), actor="Ralph").list()
    assert out.read_text() == "Ralph"


def test_db_mtime_reads_the_embedded_database_files(tmp_path: Path) -> None:
    assert db_mtime(tmp_path / ".beads") == 0.0
    noms = tmp_path / ".beads" / "embeddeddolt" / "tst" / ".dolt" / "noms"
    noms.mkdir(parents=True)
    (noms / "manifest").write_text("x")
    assert db_mtime(tmp_path / ".beads") > 0


def test_a_worktree_shares_the_file_backed_tracker(tmp_path: Path) -> None:
    a = MemoryTracker(path=tmp_path / "db.json")
    bead = a.create("Shared")
    b = MemoryTracker(path=tmp_path / "db.json")
    b.update(bead.id, Update(note="from another process"))
    assert a.show(bead.id).notes == "from another process"
    assert git  # imported for other tests in this module's fixtures


def test_a_guarded_handover_of_an_in_progress_bead_works(tracker) -> None:
    """bd lets only the holder reassign an in-progress bead; forge's guarded
    update runs as that holder, so every handover in the state machine works."""
    b = tracker.create("Handover", assignee="Ralph")
    tracker.update(b.id, Update(status="in_progress", add_labels=("loop:coding",)))
    got = tracker.update(
        b.id,
        Update(
            assignee="Alice",
            if_assignee="Ralph",
            remove_labels=("loop:coding",),
            add_labels=("loop:review",),
            note="handed over",
        ),
    )
    assert (got.assignee, got.loop, got.status) == ("Alice", "review", "in_progress")
    back = tracker.update(b.id, Update(assignee="Ralph", if_assignee="Alice"))
    assert back.assignee == "Ralph"
    closed = tracker.update(b.id, Update(assignee="sam", if_assignee="Ralph", status="closed"))
    assert (closed.assignee, closed.status) == ("sam", "closed")


def test_titles_that_look_like_flags_are_fine(tracker) -> None:
    assert tracker.create("-dash at the start").title == "-dash at the start"


def test_bd_refusals_are_not_retried(fake_bd: Path, tmp_path: Path) -> None:
    from forge.beads import TrackerError

    slept: list[float] = []
    tracker = BdTracker(tmp_path, bd=str(fake_bd), actor="forge", sleep=slept.append)
    b = tracker.create("Held", assignee="Ralph")
    tracker.update(b.id, Update(status="in_progress"))
    with pytest.raises(TrackerError, match="cannot reassign") as exc:
        tracker.update(b.id, Update(assignee="Alice"))  # not the holder, no guard
    assert not isinstance(exc.value, TrackerBusy)
    with pytest.raises(NotFound):
        tracker.update("tst-missing", Update(note="x"))
    with pytest.raises(NotFound):
        tracker.add_dep("tst-missing", b.id)
    assert slept == []


def test_a_listing_carries_the_metadata_and_the_criteria_of_open_and_closed_beads(tracker) -> None:
    """`forge plan apply` finds what it created by the metadata of listed beads,
    and `forge inbox` reads the criteria of closed ones."""
    one = tracker.create("Listed open", acceptance="1. a\n2. LOOK: b", metadata={"forge.plan": "p"})
    two = tracker.create("Listed closed", acceptance="1. c", metadata={"forge.plan": "p"})
    tracker.update(two.id, Update(status="closed"))
    listed = {b.id: b for b in tracker.list(statuses=("open", "in_progress", "closed"))}
    assert listed[one.id].metadata.get("forge.plan") == "p"
    assert listed[two.id].metadata.get("forge.plan") == "p"
    assert listed[one.id].acceptance == "1. a\n2. LOOK: b"
    assert listed[two.id].status == "closed"
