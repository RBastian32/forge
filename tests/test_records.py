"""The state folder: a growing file is read once, then only for what was added."""

from __future__ import annotations

from pathlib import Path

from forge.records import Store, Tail, append_jsonl


def test_a_growing_file_is_read_only_for_what_was_added(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    tail = Tail(path)
    assert tail.read() == []  # no file yet
    append_jsonl(path, {"n": 1})
    append_jsonl(path, {"n": 2})
    assert [r["n"] for r in tail.read()] == [1, 2]
    # a line that is still being written waits for its end; a broken one is skipped
    with path.open("a") as fh:
        fh.write("not json\n")
        fh.write('{"n": 3')
    assert [r["n"] for r in tail.read()] == [1, 2]
    with path.open("a") as fh:
        fh.write("}\n")
    rows = tail.read()
    assert [r["n"] for r in rows] == [1, 2, 3]
    assert tail.read() is rows  # nothing new: the same list, nothing read again


def test_a_file_that_was_replaced_or_cut_is_read_from_the_start(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    tail = Tail(path)
    append_jsonl(path, {"n": 1})
    append_jsonl(path, {"n": 2})
    assert len(tail.read()) == 2
    path.write_text('{"n": 9}\n')  # shorter than what was read
    assert [r["n"] for r in tail.read()] == [9]
    path.unlink()
    assert tail.read() == []


def test_the_store_gives_the_same_events_either_way(tmp_path: Path) -> None:
    store = Store(tmp_path / "state")
    store.event("notice", text="one")
    assert [e["text"] for e in store.events_so_far()] == ["one"]
    store.event("notice", text="two")
    assert [e["text"] for e in store.events_so_far()] == ["one", "two"]
    assert list(store.events()) == store.events_so_far()
    store.session_record({"session": "s1"})
    assert store.sessions_so_far() == [{"session": "s1"}]
