"""The terminal views say what forge is doing in plain words."""

from __future__ import annotations

from pathlib import Path

from test_dispatcher import Harness, code, harness_with, review_with

from forge import actions, board

from conftest import FakeEngines

ON = ("[lead]\nenabled = false\n", "")
NOW = 1_796_000_000.0


def test_names_a_person_can_read() -> None:
    assert board.title_of("core: the phone on the screen") == "The phone on the screen"
    assert board.title_of("Add a greeting") == "Add a greeting"
    assert board.model_name("cc/claude-sonnet-5-5") == "Claude Sonnet"
    assert board.model_name("cc/claude-opus-5-5") == "Claude Opus"
    assert board.model_name("codex/codex default") == "Codex"
    assert board.model_name("agy/gemini-3") == "Gemini"
    assert board.ago(20) == "under a minute" and board.ago(185) == "3 min"
    assert board.ago(3700) == "1 h 01 min"


def test_a_step_is_a_sentence() -> None:
    def said(tool: str, detail: str, **kw: str) -> str:
        return board.step({"type": "tool_call", "tool": tool, "detail": detail}, **kw)

    project = {
        "gate": "scripts/gate.sh",
        "tests": "scripts/host-test.sh",
        "prove": "scripts/prove.sh {file}",
    }
    assert said("Read", "/w/src/a.cpp", cwd="/w") == "Read src/a.cpp"
    assert said("Edit", "/w/src/a.cpp", cwd="/w") == "Edited src/a.cpp"
    assert said("Write", "/w/test/t.cpp", cwd="/w") == "Wrote test/t.cpp"
    assert (
        said("Bash", "cd /w && scripts/host-test.sh test/host/t.cpp", **project) == "Ran the tests"
    )
    assert said("Bash", "scripts/gate.sh", **project) == "Ran the project's full check"
    assert said("Bash", "FAST=1 scripts/gate.sh", **project) == "Ran the tests"
    assert said("Bash", "scripts/prove.sh test/host/review_x.cpp", **project).startswith(
        "Ran a test that proves"
    )
    assert said("Bash", "uv run pytest -q") == "Ran the tests"
    assert said("Bash", "forge handoff --summary 'done'") == "Handed the work off for review"
    assert said("Bash", 'forge park "Which?" --option A --option B') == "Stopped to ask a question"
    assert said("Bash", "git commit -m 'x'") == "Committed its changes"
    assert said("Bash", "git diff main") == "Looked at what has changed (git)"
    assert said("Grep", "draw_home").startswith("Searched the project")
    # Codex runs everything through a login shell: the command inside is what counts
    assert said("shell", '/bin/zsh -lc "forge findings submit r.json"') == "Submitted the review"
    assert said("StructuredOutput", '{"decision": "pick"}') == "Gave its answer to forge"
    assert board.step({"type": "message", "text": "The gate  passes.\nHanding off."}) == (
        "“The gate passes. Handing off.”"
    )
    raw = {"type": "message", "text": '{ "rulings": [ { "id": "r2-2", "ruling": "blocks" } ] }'}
    assert board.step(raw) == "Gave its answer to forge"
    cut = [{"at": "t", "text": "Read src/ble_ga..., src/phone.cpp, components/p…"}]
    assert board.grouped(cut) == [{"at": "t", "text": "Read 1 file: phone.cpp"}]
    for text in (said("Bash", "ls -la"), said("Bash", "python3 x.py")):
        assert text.startswith(("Searched the project", "Ran a command"))


def test_steps_of_the_same_kind_become_one_line() -> None:
    steps = [
        {"at": "t1", "text": "Read src/a.cpp, src/b.hpp"},
        {"at": "t2", "text": "Read test/host/a.cpp:10-40"},
        {"at": "t3", "text": "Ran the tests"},
        {"at": "t4", "text": "Ran the tests"},
        {"at": "t5", "text": "Edited src/a.cpp"},
        {"at": "t6", "text": "Read src/c.cpp"},
    ]
    assert board.grouped(steps) == [
        # two files of the same name in different folders are two files
        {"at": "t1", "text": "Read 3 files: a.cpp, b.hpp, a.cpp"},
        {"at": "t3", "text": "Ran the tests (2 times)"},
        {"at": "t5", "text": "Edited src/a.cpp"},
        {"at": "t6", "text": "Read 1 file: c.cpp"},
    ]


def sample() -> dict:
    return {
        "project": "demo",
        "human": "sam",
        "running": True,
        "started": "2026-11-30T22:21:54-0500",
        "lead_on": True,
        "lead_name": "Lead",
        "working": [
            {
                "id": "tst-5",
                "title": "The Bluetooth link",
                "tier": "hard",
                "round": 2,
                "state": "review",
                "who": "Alice",
                "doing": "reviewing",
                "since": "2026-11-30T22:54:49-0500",
                "model": "Codex",
            }
        ],
        "waiting": [
            {
                "id": "tst-6",
                "title": "Wire it up",
                "tier": "hard",
                "round": 0,
                "state": "new",
                "after": ["The Bluetooth link", "The pairing page"],
            },
        ],
        "idle": [{"id": "tst-9", "title": "Later", "tier": "", "round": 0, "state": "new"}],
        "needs": [
            {
                "id": "tst-7",
                "title": "The pairing page",
                "kind": "parked",
                "why": "Parked by Tess: Which planet should it greet?",
                "command": 'forge decide tst-7 "<what to do>"',
            }
        ],
        "with_lead": [],
        "later": 2,
        "done": [
            {
                "id": "tst-1",
                "title": "Decide whether the phone is near",
                "at": "2026-11-30T22:32:05-0500",
                "round": 1,
            },
            {
                "id": "tst-2",
                "title": "The pairing window",
                "at": "2026-11-30T22:43:55-0500",
                "round": 3,
            },
        ],
        "decided": [
            {
                "ts": "2026-11-30T22:57:05-0500",
                "bead": "tst-3",
                "title": "core: the strip",
                "decision": "pick",
                "text": "Add a strip",
                "reason": "r",
            },
            {
                "ts": "2026-11-30T22:59:05-0500",
                "bead": "tst-4",
                "decision": "escalate",
                "text": "",
                "reason": "a product choice",
            },
        ],
        "spent_today": 44.84,
        "cap_today": 60.0,
        "usage": [
            {"provider": "claude", "five_hour": 20.0, "weekly": 17.0, "hot": ""},
            {"provider": "agy", "five_hour": None, "weekly": None, "hot": ""},
        ],
    }


def test_the_board_reads_as_sentences_not_states() -> None:
    text = "\n".join(board.render_board(sample(), width=100, now=NOW))
    assert "FORGE  demo   running   Lead answers questions" in text
    assert "░  2 of 5 tasks done\n" in text
    assert "1 being worked on · 1 waiting their turn · 1 stopped with a question" in text
    assert "spent today $44.84 of $60 (est., every project)" in text
    # what waits for the person comes first, with the question and what to type
    assert text.index("NEEDS YOU") < text.index("BEING WORKED ON") < text.index("DONE IN THIS RUN")
    assert "Tess asks: Which planet should it greet?" in text
    assert 'What to do: forge decide tst-7 "<what to do>"' in text
    assert "Not urgent: 2 item(s) to look over (forge inbox)." in text
    counted = {**sample(), "later": {"follow-up": 1, "merged": 41}}
    assert "Not urgent: 1 suggestion(s) to fix or close and 41 merged task(s) to look over" in (
        "\n".join(board.render_board(counted, width=110, now=NOW))
    )
    assert "Alice is reviewing it (round 2)" in text and "· Codex" in text
    assert "starts when these are done: The Bluetooth link; The pairing page" in text
    assert "Not handed to the team: 1 (tst-9)" in text
    assert "passed review first time" in text and "3 review rounds" in text
    assert "22:57  The strip  (tst-3)\n       chose: Add a strip" in text
    assert "(tst-4)\n       passed to you: a product choice" in text
    assert "20% of 5 hours" in text and "17% of the week" in text and "Gemini  not known" in text
    # the stopped bead is listed once, under what needs the person
    assert text.count("The pairing page  (tst-7)") == 1
    for word in ("merge-wait", "loop:", " r1", "P2", "escalated", "parked"):
        assert word not in text, word
    assert all(len(line) <= 100 for line in text.splitlines())


def test_a_quiet_board_says_so() -> None:
    data = sample()
    data.update(
        working=[], waiting=[], needs=[], done=[], decided=[], idle=[], later=0, running=False
    )
    text = "\n".join(board.render_board(data, width=90, now=NOW))
    assert "NOT RUNNING (start it with: forge run)" in text
    assert "0 of 0 tasks done" in text
    assert text.count("Nothing") >= 4


def test_a_seat_says_who_does_what_and_shows_whole_entries() -> None:
    data = {
        "seat": "coder-1",
        "working": True,
        "running": True,
        "who": "Ralph",
        "doing": "coding",
        "bead": "tst-5",
        "title": "The Bluetooth link",
        "since": "2026-11-30T22:54:49-0500",
        "ended": "",
        "outcome": "",
        "model": "Claude Opus",
        "count": 3,
        "steps": [
            {"at": "2026-11-30T22:55:00-0500", "text": "Read 2 files: a.cpp, b.hpp"},
            {"at": "2026-11-30T22:56:00-0500", "text": "“" + "word " * 60 + "”"},
            {"at": "2026-11-30T22:57:00-0500", "text": "Ran the tests"},
        ],
    }
    lines = board.render_seat(data, width=70, height=12, now=NOW)
    text = "\n".join(lines)
    assert lines[0] == " CODER 1 · Ralph   working"
    assert "Ralph is coding: The Bluetooth link (tst-5)" in text
    assert "Claude Opus · 3 steps" in text
    assert lines[-1].strip().endswith("Ran the tests")
    # no room for the long quote and the first read: an entry is shown whole or not at all
    body = lines[lines.index(" What it has done, newest last") + 1 :]
    assert all(line.startswith("   22:") or line.startswith(" " * 10) for line in body)
    assert body[0].startswith("   22:")
    idle = {**data, "working": False, "ended": "2026-11-30T22:58:00-0500", "outcome": "ok"}
    said = " ".join("\n".join(board.render_seat(idle, width=70, height=12, now=NOW)).split())
    assert "CODER 1 · Ralph idle" in said
    assert "Last: Ralph was coding The Bluetooth link (tst-5); finished at" in said
    empty = {**data, "working": False, "bead": "", "who": "", "steps": [], "running": False}
    assert board.render_seat(empty, width=70, height=12, now=NOW)[-1] == (
        " Nothing yet. forge is not running."
    )


def test_the_board_is_gathered_from_a_real_project(repo: Path, engines: FakeEngines) -> None:
    h: Harness = harness_with(repo, engines, "")  # the lead off
    first, second = h.bead("core: add a greeting"), h.bead("Add a farewell")
    ask = ["forge", "park", "Which planet?", "--option", "Mars", "--option", "Venus"]
    h.engines.plan(
        {"match": {"role": "coder", "bead": first.id}, "steps": code()},
        {"match": {"role": "coder", "bead": second.id}, "steps": [{"run": ask}]},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(merge=True)
    data = board.gather(h.project)
    assert [d["title"] for d in data["done"]] == ["Add a greeting"]
    assert [(n["id"], n["kind"]) for n in data["needs"]] == [(second.id, "parked")]
    assert data["with_lead"] == [] and not data["lead_on"] and not data["running"]
    text = "\n".join(board.render_board(data, width=100))
    assert "Ralph asks: Which planet?" in text and "1 of 2 tasks done" in text
    seat = board.gather_seat(h.project, "coder-1")
    assert seat["who"] == "Ralph" and not seat["working"] and seat["bead"] in (first.id, second.id)
    assert board.seats(h.project.cfg) == [
        "coder-1",
        "coder-2",
        "review",
        "tester",
        "lead",
        "judge",
    ]
    assert actions and board.render_seat(seat, 80, 20)[0].startswith(" CODER 1 · Ralph")


def test_the_tester_has_a_seat_and_the_coders_desk_says_who_it_waits_for(
    repo: Path, engines: FakeEngines
) -> None:
    # The tester writes a task's tests at the coder's desk before the coder
    # starts. Its own seat follows it there; the coder's pane shows the coder.
    import json
    import os
    import time

    h = harness_with(repo, engines, "")
    first = h.bead("core: add a greeting")
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    store = h.project.store
    store.event("session_started", session="s-t", bead=first.id, role="tester", slot="coder-1")
    store.event(
        "tool_call",
        session="s-t",
        bead=first.id,
        role="tester",
        tool="Write",
        detail="tests/test_greet.py",
    )
    store.event(
        "tests_written", bead=first.id, by="claude", files=["tests/test_greet.py", "tests/fakes.py"]
    )
    store.event("check", bead=first.id, what="tests-first", status="proved", passed=True)
    store.run_path.parent.mkdir(parents=True, exist_ok=True)
    store.run_path.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "running": True,
                "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 600)),
                "sessions": [
                    {"slot": "coder-1", "session": "s-t", "bead": first.id, "title": first.title,
                     "role": "tester", "kind": "test", "label": "cc/sonnet", "started": now}
                ],
            }
        )
    )  # fmt: skip
    tess = board.gather_seat(h.project, "tester")
    assert tess["working"] and tess["who"] == "Tess" and tess["bead"] == first.id
    (written,) = tess["tests"]
    assert written["files"] == ["test_greet.py", "fakes.py"] and written["check"] == "proved"
    text = " ".join("\n".join(board.render_seat(tess, 78, 30)).split())
    assert "TESTER · Tess working" in text
    assert "Tess is writing the tests for: Add a greeting" in text
    assert "Tests written in this run" in text and "2 files: test_greet.py, fakes.py" in text
    assert "they failed before the code existed, as they should" in text
    # the coder's desk: Ralph is not working, and the pane says whose turn it is
    desk = board.gather_seat(h.project, "coder-1")
    assert not desk["working"] and desk["waiting_for"]["who"] == "Tess"
    said = " ".join("\n".join(board.render_seat(desk, 78, 20)).split())
    assert "CODER 1" in said and "Now waiting for Tess's tests on: Add a greeting" in said
    # an honest word when the check of "failed first" could not run
    store.event("check", bead=first.id, what="tests-first", status="error", passed=False)
    again = "\n".join(board.render_seat(board.gather_seat(h.project, "tester"), 78, 30))
    assert "whether they failed first could not be checked" in " ".join(again.split())


def test_the_review_pane_stays_the_reviewers_when_the_judge_rules(
    repo: Path, engines: FakeEngines
) -> None:
    # Found by the person on a real run: "why is Alice gone?" The judge ruled
    # on her findings for eight seconds, and the pane then showed the judge
    # and nothing of her review.
    h = harness_with(repo, engines, "")
    bead = h.bead("core: add a greeting")
    store = h.project.store
    store.event(
        "tool_call", session="s-r", bead=bead.id, role="reviewer", tool="Read", detail="a.py"
    )
    store.event("message", session="s-r", bead=bead.id, role="reviewer", text="Two findings.")
    store.event(
        "session_ended", session="s-r", bead=bead.id, role="reviewer", slot="review", outcome="ok"
    )
    store.event("tool_call", session="s-j", bead=bead.id, role="judge", tool="Read", detail="b.py")
    store.event(
        "session_ended", session="s-j", bead=bead.id, role="judge", slot="review", outcome="ok"
    )
    seat = board.gather_seat(h.project, "review")
    assert seat["who"] == "Alice" and seat["doing"] == "reviewing"
    text = " ".join("\n".join(board.render_seat(seat, 78, 24)).split())
    assert "REVIEW · Alice idle" in text
    assert "Last: Alice was reviewing Add a greeting" in text
    assert "“Two findings.”" in text  # her steps, not the judge's
    assert "Judge then ruled on the findings" in text
    assert "b.py" not in text
    # while the judge is ruling, the pane says so and is still Alice's
    import json
    import os
    import time

    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    store.run_path.parent.mkdir(parents=True, exist_ok=True)
    store.run_path.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "running": True,
                "started": now,
                "sessions": [
                    {"slot": "review", "session": "s-j2", "bead": bead.id, "role": "judge",
                     "title": bead.title, "kind": "judge", "label": "codex", "started": now}
                ],
            }
        )
    )  # fmt: skip
    live = board.gather_seat(h.project, "review")
    said = " ".join("\n".join(board.render_seat(live, 78, 24)).split())
    assert "REVIEW · Alice working" in said
    assert "Judge is ruling on Alice's findings for: Add a greeting" in said


def test_the_judge_has_a_seat_with_its_rulings(repo: Path, engines: FakeEngines) -> None:
    h = harness_with(repo, engines, "")
    bead = h.bead("core: add a greeting")
    store = h.project.store
    store.event("tool_call", session="s-j", bead=bead.id, role="judge", tool="Read", detail="b.py")
    store.event(
        "ruling", session="s-j", bead=bead.id, round=1, id="r1-2", ruling="blocks",
        reason="AC4 asks for it.", title="The greeting is lost on an empty name",
    )  # fmt: skip
    store.event(
        "ruling", session="s-j", bead=bead.id, round=1, id="r1-3", ruling="does_not_block",
        reason="Outside the supported range.", title="Names longer than 100 characters",
    )  # fmt: skip
    store.event(
        "session_ended", session="s-j", bead=bead.id, role="judge", slot="review", outcome="ok"
    )
    assert "judge" in board.seats(h.project.cfg)
    seat = board.gather_seat(h.project, "judge")
    assert seat["who"] == "Judge" and not seat["working"] and len(seat["rulings"]) == 2
    text = " ".join("\n".join(board.render_seat(seat, 78, 30)).split())
    assert "JUDGE · Judge idle" in text
    assert "Last: Judge was ruling on the review of Add a greeting" in text
    assert "Rulings in this run" in text
    assert "blocks: The greeting is lost on an empty name" in text
    assert "does not block: Names longer than 100 characters" in text
    assert "AC4 asks for it." in text
    # a short pane: the rulings matter more than the judge's last steps
    short = board.render_seat(seat, 68, 12)
    assert len(short) <= 12
    assert " Rulings in this run" in short and " What it did then" not in short
    assert "blocks: The greeting is lost" in " ".join("\n".join(short).split())


def test_second_alice_has_her_own_seat_panel_and_pane(repo: Path, engines: FakeEngines) -> None:
    from forge import ui
    from forge.setup import layout

    h = harness_with(repo, engines, "", replace=("coder = 2", "coder = 3\nreviewer = 2"))
    cfg = h.project.cfg
    live = [
        {"slot": "review", "role": "reviewer", "bead": h.bead("One").id},
        {"slot": "review-2", "role": "reviewer", "bead": h.bead("Two").id},
    ]
    assert "review-2" in board.seats(cfg)
    assert "agent-review-2" in layout.all_kinds(cfg)
    assert layout.pane_argv(cfg, "agent-review-2")[:3] == ["forge", "agent", "review-2"]
    panels = [p for p in ui.agents(h.project, live, [], []) if p["role"] == "reviewer"]
    assert [p["slot"] for p in panels] == ["review", "review-2"]
    for panel, job in zip(panels, live, strict=True):
        assert [j["bead"] for j in panel["jobs"]] == [job["bead"]]
        h.project.store.event("session_ended", **job, session=job["slot"], outcome="ok")
    second = board.gather_seat(h.project, "review-2")
    assert second["who"] == "Alice" and second["bead"] == live[1]["bead"]
    assert "REVIEW 2" in " ".join(board.render_seat(second, 78, 24))


def test_ruling_follows_the_review_even_when_the_judge_uses_another_slot(
    repo: Path, engines: FakeEngines
) -> None:
    h = harness_with(repo, engines, "", replace=("coder = 2", "coder = 2\nreviewer = 2"))
    b = h.bead()
    event = h.project.store.event
    event("session_ended", role="reviewer", slot="review-2", session="s1", bead=b.id)
    event("session_ended", role="judge", slot="review", session="s2", bead=b.id)
    assert not board.gather_seat(h.project, "review")["bead"]
    second = board.gather_seat(h.project, "review-2")
    assert second["bead"] == b.id and second["ruled"]["who"] == "Judge"
    event("session_ended", role="reviewer", slot="review", session="s3", bead=b.id)
    assert "ruled" not in board.gather_seat(h.project, "review")
