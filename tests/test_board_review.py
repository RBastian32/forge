"""Defects an independent review found in forge board and forge agent.

Each is shown by a test here before it was fixed (2026-11-30).
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from test_dispatcher import Harness, code, harness_with, review_with

from forge import actions, board, lead

LEAD_ON = ("[lead]\nenabled = false\n", "")
ASK = ["forge", "park", "Which planet?", "--option", "Greet Mars", "--option", "Greet Venus"]


def iso(ago: float = 0.0) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - ago))


def dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def run_json(h: Harness, *sessions: dict, pid: int | None = None, started: float = 600) -> None:
    """What `forge run` writes while it is going (dispatcher.write_run_state)."""
    path = h.project.store.run_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "pid": os.getpid() if pid is None else pid,
                "project": "demo",
                "started": iso(started),
                "updated": iso(),
                "running": True,
                "sessions": list(sessions),
            }
        )
    )


def said(tool: str, detail: str, **kw: str) -> str:
    return board.step({"type": "tool_call", "tool": tool, "detail": detail}, **kw)


# The three commands of the real project (smart-backpack-forge/forge.toml), as
# gather_seat passes them to step().
BACKPACK = {
    "gate": "scripts/gate.sh",
    "tests": "scripts/host-test.sh",
    "prove": "scripts/prove.sh {file}",
}
# forge's own defaults (config.py: project.gate, tests.command, review.repro_command).
DEFAULTS = {
    "gate": "uv run ruff check && uv run pytest -q",
    "tests": "uv run pytest -q",
    "prove": "uv run pytest -q -p no:cacheprovider {file}",
}


# ---- 1. the board while forge itself merges --------------------------------------------


def test_the_board_is_drawn_while_forge_merges(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "")
    bead = h.bead()
    # the row forge run writes for its own merge job (seen in the real run.json)
    run_json(
        h,
        {
            "slot": "merge",
            "session": "",
            "bead": bead.id,
            "title": bead.title,
            "role": "forge",
            "kind": "merge",
            "tier": "standard",
            "label": "",
            "effort": "",
            "started": iso(30),
        },
    )
    data = board.gather(h.project)  # AttributeError: 'Agents' object has no attribute 'forge'
    text = "\n".join(board.render_board(data, 100))
    assert "Add a greeting" in text


def test_the_apps_page_is_drawn_while_forge_merges(repo: Path, engines) -> None:
    from forge import ui

    h = harness_with(repo, engines, "")
    bead = h.bead()
    run_json(
        h,
        {"slot": "merge", "session": "", "bead": bead.id, "title": bead.title, "role": "forge",
         "kind": "merge", "label": "", "started": iso(30)},
    )  # fmt: skip
    snap = ui.snapshot(h.project)  # was: AttributeError: 'Agents' object has no attribute 'forge'
    cards = [c for lane in snap["board"] for c in lane["beads"] if c["id"] == bead.id]
    assert cards and cards[0]["who"] == "forge"


# ---- 2. step(): the project's commands are matched as substrings -----------------------


def test_reading_the_gate_script_is_not_running_the_gate() -> None:
    # both seen in the real project's events.jsonl
    got = said("shell", "/bin/zsh -lc 'cat scripts/host-test.sh scripts/gate.sh'", **BACKPACK)
    assert got.startswith("Read "), got


def test_reading_the_prove_script_is_not_proving_a_finding() -> None:
    got = said("Read", "/w/scripts/prove.sh", cwd="/w", **BACKPACK)
    assert got == "Read scripts/prove.sh", got


def test_with_forges_default_commands_a_lint_run_is_not_a_proof() -> None:
    got = said("Bash", "uv run ruff check", **DEFAULTS)
    assert got == "Checked the code's style and types", got


def test_with_forges_default_commands_a_test_run_is_a_test_run() -> None:
    got = said("Bash", "uv run pytest -q tests/test_x.py", **DEFAULTS)
    assert got in ("Ran the tests", "Ran the project's full check"), got


# ---- 3. step(): a mention of a forge command is not the command -------------------------


def test_asking_for_help_is_not_handing_off() -> None:
    # seen in the real project's events.jsonl
    got = said("shell", "/bin/zsh -lc 'git status --short; git diff --check; forge handoff --help'")
    assert got != "Handed the work off for review", got


def test_searching_for_the_words_is_not_parking() -> None:
    got = said("shell", "/bin/zsh -lc \"rg -n 'forge park' docs AGENTS.md\"")
    assert got.startswith("Searched the project"), got


def test_listing_findings_is_not_submitting_the_review() -> None:
    got = said("Bash", "forge findings list tst-1")
    assert got != "Submitted the review", got


# ---- 4. a seat after forge run died -----------------------------------------------------


def test_a_seat_is_not_working_when_forge_run_died(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "")
    bead = h.bead()
    run_json(
        h,
        {
            "slot": "coder-1",
            "session": "s-1",
            "bead": bead.id,
            "title": bead.title,
            "role": "coder",
            "kind": "code",
            "label": "cc/claude-opus-5-5",
            "started": iso(7200),
            "worktree": "/w",
        },
        pid=dead_pid(),  # forge run was killed: run.json still says running
    )
    assert board.gather(h.project)["running"] is False  # the board knows
    seat = board.gather_seat(h.project, "coder-1")
    text = "\n".join(board.render_seat(seat, 80, 20))
    assert not seat["working"], text


# ---- 5. DONE IN THIS RUN beyond the eight newest closed beads ---------------------------


def test_a_bead_merged_in_this_run_keeps_its_title(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "")
    first = h.bead("core: add a greeting")
    h.engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    assert [d["title"] for d in board.gather(h.project)["done"]] == ["Add a greeting"]
    # eight suggestions filed later are given up (closed, nothing merged)
    for i in range(8):
        later = h.bead(f"Suggestion {i}")
        assert actions.drop(h.project, later.id, "not now").ok
    done = board.gather(h.project)["done"]
    assert [d["id"] for d in done] == [first.id]
    assert done[0]["title"] == "Add a greeting", done


# ---- 6. the summary line, and what to type ------------------------------------------------


def test_a_task_that_waits_is_counted_while_the_lead_decides_another(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "")  # the lead off while the coder asks
    asked = h.bead("Add a greeting")
    h.engines.plan({"match": {"role": "coder"}, "steps": [{"run": ASK}]})
    h.run()
    assert h.show(asked.id).loop == "parked"
    lead.switch(h.project, True)
    waits = h.bead("Add a farewell")  # assigned, not started
    run_json(
        h,
        {
            "slot": "aux",
            "session": "s-lead",
            "bead": asked.id,
            "title": asked.title,
            "role": "lead",
            "kind": "lead",
            "label": "cc/claude-opus-5-5",
            "started": iso(20),
        },
    )
    data = board.gather(h.project)
    assert [w["id"] for w in data["working"]] == [asked.id]
    assert [w["id"] for w in data["waiting"]] == [waits.id]
    text = "\n".join(board.render_board(data, 100))
    assert "1 waiting their turn" in text, text.splitlines()[2:5]


def test_a_plan_that_waits_is_not_answered_with_forge_decide(repo: Path, engines) -> None:
    from forge.beads import Update

    h = harness_with(repo, engines, "")
    epic = h.bead("Build the thing", issue_type="epic")
    h.project.tracker.update(
        epic.id, Update(add_labels=("loop:plan-review",), assignee="sam", status="in_progress")
    )
    data = board.gather(h.project)
    assert [(n["id"], n["kind"]) for n in data["needs"]] == [(epic.id, "plan")]
    text = "\n".join(board.render_board(data, 100))
    # what the board tells the person to type does not work for this stop
    tried = actions.safe(lambda _a: actions.decide(h.project, epic.id, "ok"), None)
    assert not tried.ok and "plan-review" in tried.message, tried.message
    assert "1 stopped with a question" not in text, text.splitlines()[3]
    assert f"forge decide {epic.id}" not in text, text


# ---- 7. the usage line -----------------------------------------------------------------


def test_the_usage_line_shows_all_three_subscriptions_at_100_columns() -> None:
    import test_board

    data = test_board.sample()
    data["usage"] = [  # ui.windows always returns these three rows
        {"provider": "claude", "five_hour": 32.0, "weekly": 18.0, "hot": ""},
        {"provider": "codex", "five_hour": 33.0, "weekly": 29.0, "hot": ""},
        {"provider": "agy", "five_hour": None, "weekly": None, "hot": ""},
    ]
    lines = board.render_board(data, width=100, now=test_board.NOW)
    assert any("Gemini" in line and "not known" in line for line in lines), lines[-1]


def test_geminis_usage_is_read_from_the_reading_forge_keeps(repo: Path, engines) -> None:
    from forge import usage

    h = harness_with(repo, engines, "")
    path = usage.agy_shared_path()  # under the test's own HOME
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    path.write_text(
        json.dumps(
            {
                "at": now - 60,
                "five_hour": 0.0,
                "five_hour_resets_at": now + 9000,
                "weekly": 88.0,
                "weekly_resets_at": now + 90000,
                "source": "agy",
            }
        )
    )
    assert usage.Usage(h.project.cfg).quota("agy").weekly == 88.0  # what forge run sees
    data = board.gather(h.project)
    agy = next(r for r in data["usage"] if r["provider"] == "agy")
    text = "\n".join(board.render_board(data, 140))
    assert agy["weekly"] == 88.0, text.splitlines()[-1]


# ---- 8. the board in a pane ---------------------------------------------------------------


def test_the_top_of_the_board_stays_on_the_screen(
    repo: Path, engines, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import shutil

    from forge import cli

    h = harness_with(repo, engines, "")
    for i in range(20):
        h.bead(f"Task number {i}")
    monkeypatch.setattr(shutil, "get_terminal_size", lambda *_a, **_k: os.terminal_size((100, 40)))
    assert cli.main(["board", "--project", str(repo)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith(" FORGE  demo")
    # the header, the progress and NEEDS YOU are the first lines; a pane shows the last 40
    assert len(lines) <= 40, f"{len(lines)} lines drawn in a pane of 40"


# ---- 9. files of the same name --------------------------------------------------------------


def test_three_files_read_are_three_files() -> None:
    steps = [  # the input of tests/test_board.py::test_steps_of_the_same_kind_become_one_line
        {"at": "t1", "text": "Read src/a.cpp, src/b.hpp"},
        {"at": "t2", "text": "Read test/host/a.cpp:10-40"},
    ]
    (line,) = board.grouped(steps)
    assert line["text"].startswith("Read 3 files"), line["text"]


# ---- 10. the lead's seat ---------------------------------------------------------------------


def test_the_leads_seat_shows_the_lead(repo: Path, engines) -> None:
    h = harness_with(repo, engines, "")
    bead = h.bead(labels=[])  # no tier: forge sizes it first, in the slot the lead also uses
    h.engines.plan(
        {
            "match": {"role": "classifier"},
            "steps": [{"result": {"structured": {"tier": "standard"}}}],
        },
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run()
    assert "classifier" in [s["role"] for s in h.sessions()], h.log()
    seat = board.gather_seat(h.project, "lead")
    text = "\n".join(board.render_seat(seat, 80, 20))
    assert bead.id and not seat["bead"], text  # the lead has done nothing in this project


def test_a_view_does_not_start_the_gemini_cli(repo: Path, engines) -> None:
    import threading

    h = harness_with(repo, engines, "")
    h.bead()
    board.gather(h.project)
    for thread in threading.enumerate():
        if thread is not threading.current_thread() and thread.daemon:
            thread.join(timeout=30)
    started = [c["argv"] for c in h.engines.calls() if c.get("engine") == "agy"]
    assert started == [], started
