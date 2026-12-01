"""forge stats: exact numbers from hand-written data, and a real run through the dispatcher."""

# ruff: noqa: E501
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from cli_extra import observability as observability  # noqa: F401
from test_dispatcher import HANDOFF, Harness, code, finding, review_with, rule  # noqa: F401
from test_dispatcher import h as h  # noqa: F401

from forge import cli, stats
from forge.api import Project
from forge.records import append_jsonl

T0 = datetime(2026, 11, 2, 10, 0, tzinfo=UTC).timestamp()


def iso(offset: float = 0.0, base: float = T0) -> str:
    return datetime.fromtimestamp(base + offset, UTC).strftime("%Y-%m-%dT%H:%M:%S%z")


def sess(
    n: int, bead: str, role: str, tier: str, cost: float | None, turns: int, outcome: str = "ok",
    started: str = "2026-11-02T10:00:00+0000",
) -> dict:  # fmt: skip
    return {
        "session": f"s{n}", "bead": bead, "role": role, "tier": tier, "cost_usd": cost,
        "cost_kind": "reported" if cost is not None else "unknown", "turns": turns,
        "outcome": outcome, "started": started,
    }  # fmt: skip


SESSIONS = [
    sess(1, "tst-A", "coder", "standard", 0.50, 10),
    sess(2, "tst-A", "reviewer", "standard", 0.25, 4),
    sess(3, "tst-B", "coder", "hard", None, 30, "max_turns"),
    sess(4, "tst-B", "reviewer", "hard", 1.00, 8),
    sess(5, "tst-B", "coder", "hard", 0.25, 50, "crash", started="2026-10-01T10:00:00+0000"),
    sess(6, "tst-C", "coder", "standard", 0.10, 6, "timeout"),
    sess(7, "tst-C", "judge", "standard", 0.05, 2, "limit"),
]


def ev(type_: str, bead: str = "", at: float = 0.0, **kw) -> dict:
    row = {"ts": iso(at), "type": type_, **kw}
    if bead:
        row["bead"] = bead
    return row


def sc(bead: str, action: str, rnd: int | None = None, at: float = 0.0) -> dict:
    return ev("state_changed", bead, at, action=action, **({"round": rnd} if rnd else {}))


EVENTS = [
    # A passes in round 1; B in round 3; C in round 2 (no round recorded on the pass)
    sc("tst-A", "handoff", 1), sc("tst-A", "pass", 1),
    sc("tst-B", "handoff", 1), sc("tst-B", "return", 1), sc("tst-B", "handoff", 2),
    sc("tst-B", "return", 2), sc("tst-B", "handoff", 3), sc("tst-B", "pass", 3),
    sc("tst-C", "handoff", 1), sc("tst-C", "return", 1), sc("tst-C", "handoff", 2),
    sc("tst-C", "pass"),
    sc("tst-D", "handoff", 1),
    # rulings
    ev("ruling", "tst-A", id="r1-1", round=1, ruling="not_blocking"),
    ev("ruling", "tst-B", id="r1-1", round=1, ruling="blocks"),
    ev("ruling", "tst-B", id="r2-1", round=2, ruling="blocks"),
    ev("ruling", "tst-B", id="r2-2", round=2, ruling="follow_up"),
    ev("ruling", "tst-C", id="r1-1", round=1, ruling="spec_question"),
    ev("ruling", "tst-E", id="r1-1", round=1, ruling="blocks"),
    # decisions: A fix against all-not-blocking (overruled), B accept against blocks (overruled),
    # C accept on a spec question (not), E fix on a block (not), D accept with no ruling (not judged)
    ev("decision", "tst-A", outcome="fix"), ev("decision", "tst-B", outcome="accept"),
    ev("decision", "tst-C", outcome="accept"), ev("decision", "tst-E", outcome="fix"),
    ev("decision", "tst-D", outcome="accept"), ev("decision", "tst-D", outcome="review"),
    # findings: B f1 reported twice counts once
    ev("finding", "tst-A", id="r1-1", round=1, proposed=True),
    ev("finding", "tst-B", id="r1-1", round=1, proposed=False),
    ev("finding", "tst-B", id="r1-1", round=1, proposed=True),
    ev("finding", "tst-B", id="r1-2", round=1, proposed=False, demoted="style"),
    # promotions
    ev("promotion", "tst-B", source="standard", target="hard"),
    ev("promotion", "tst-C", source="standard", target="hard"),
    ev("promotion", "tst-D", source="hard", target="expert"),
    # limits: two anthropic waits that overlap (10:00-11:00 and 10:30-11:30), one openai inside them
    ev("rate_limit", "", 0, provider="anthropic", until=T0 + 3600, counted_as_session=True),
    ev("rate_limit", "", 1800, provider="anthropic", until=T0 + 5400, counted_as_session=False),
    ev("rate_limit", "", 900, provider="openai", until=iso(900 + 1800), counted_as_session=False),
    ev("rate_limit", "", 90000, provider="openai", until=T0 + 90000 - 5),  # already over: no wait
]  # fmt: skip


def run(sessions=SESSIONS, events=EVENTS, **kw) -> dict:
    return stats.compute(sessions, events, **kw)


def test_cost_is_summed_per_bead_tier_and_role_and_unknowns_are_kept_apart() -> None:
    cost = run()["cost"]
    assert cost["total"] == {"sessions": 7, "cost_usd": 2.15, "unknown": 1}
    assert cost["by_bead"]["tst-A"] == {"sessions": 2, "cost_usd": 0.75, "unknown": 0}
    assert cost["by_bead"]["tst-B"] == {"sessions": 3, "cost_usd": 1.25, "unknown": 1}
    assert (
        cost["by_tier"]["hard"]["sessions"] == 3 and cost["by_tier"]["standard"]["cost_usd"] == 0.9
    )
    assert cost["by_role"]["coder"] == {"sessions": 4, "cost_usd": 0.85, "unknown": 1}
    assert set(cost["by_role"]) == {"coder", "reviewer", "judge"}


def test_turns_per_role_median_p90_and_max() -> None:
    turns = run()["turns"]
    assert turns["coder"] == {"sessions": 4, "median": 20, "p90": 50, "max": 50}
    assert turns["reviewer"] == {"sessions": 2, "median": 6, "p90": 8, "max": 8}
    assert turns["judge"]["max"] == 2


def test_tokens_sent_per_role_and_the_size_of_the_first_request() -> None:
    def tok(n: int, role: str, engine: str, first: int, write: int, read: int) -> dict:
        return {
            **sess(n, "tst-A", role, "standard", 0.1, 4),
            "engine": engine, "first_prompt_tokens": first, "input_tokens": 10,
            "cache_write_tokens": write, "cache_read_tokens": read, "output_tokens": 100,
        }  # fmt: skip

    rows = [
        tok(1, "coder", "claude", 8000, 8000, 30000),
        tok(2, "coder", "claude", 7000, 500, 40000),
        tok(3, "reviewer", "codex", 96000, 0, 71000),  # a whole turn: not a first request
        sess(4, "tst-A", "judge", "standard", 0.1, 1),  # recorded before forge kept these
    ]
    data = stats.compute(rows, [])
    assert data["tokens"]["coder"] == {
        "sessions": 2, "input": 20, "cache_write": 8500, "cache_read": 70000, "output": 200,
        "first_prompt_median": 7500,
    }  # fmt: skip
    assert data["tokens"]["reviewer"]["first_prompt_median"] is None
    assert "judge" not in data["tokens"]
    text = stats.render(data)
    assert "coder            8,500 / 70,000 / 20 / 200 in 2 sessions" in text
    assert "first request median 7,500 tokens" in text


def test_percentile_is_nearest_rank() -> None:
    assert stats.percentile(list(range(1, 11)), 90) == 9
    assert stats.percentile([7], 90) == 7
    assert stats.percentile(list(range(1, 101)), 90) == 90


def test_sessions_are_counted_by_outcome() -> None:
    assert run()["outcomes"] == {
        "ok": 3,
        "crash": 1,
        "timeout": 1,
        "limit": 1,
        "outage": 0,
        "max_turns": 1,
        "budget": 0,
    }


def test_review_rounds_say_in_which_round_beads_passed() -> None:
    rr = run()["review_rounds"]
    assert rr["passed_in_round"] == {"1": 1, "2": 1, "3+": 1}
    assert rr["beads_passed"] == 3 and rr["returns"] == 3 and rr["in_review"] == 1


def test_rulings_are_counted_by_kind() -> None:
    assert run()["rulings"] == {"blocks": 3, "not_blocking": 1, "follow_up": 1, "spec_question": 1}


def test_the_human_overruling_the_judge_is_counted_with_a_percentage() -> None:
    assert run()["overruled"] == {"decisions": 6, "judged": 4, "overruled": 2, "percent": 50.0}


def test_the_latest_round_of_rulings_is_the_one_that_counts() -> None:
    events = [
        ev("ruling", "tst-B", id="r1-1", round=1, ruling="blocks"),
        ev("ruling", "tst-B", id="r2-1", round=2, ruling="not_blocking"),
        ev("decision", "tst-B", outcome="fix"),  # round 2 ruled nothing blocking: overruled
    ]
    assert run([], events)["overruled"]["overruled"] == 1


def test_findings_proposed_and_demoted_by_the_policy() -> None:
    assert run()["findings"] == {"total": 3, "proposed": 2, "demoted": 1}


def test_promotions_are_counted_by_tier_pair() -> None:
    assert run()["promotions"] == {
        "count": 3,
        "by_tier": {"hard -> expert": 1, "standard -> hard": 2},
    }


def test_overlapping_rate_limit_waits_are_merged() -> None:
    rl = run()["rate_limits"]
    assert rl["count"] == 4
    assert rl["by_provider"]["anthropic"] == {"limits": 2, "wait_seconds": 5400}
    assert rl["by_provider"]["openai"]["wait_seconds"] == 1800
    assert rl["wait_seconds"] == 5400  # the openai wait lies inside the anthropic one
    assert rl["not_counted_as_session"] == 2


def test_merge_intervals() -> None:
    assert stats.merge_intervals([(5, 9), (1, 3), (2, 4), (9, 10), (7, 7)]) == [(1, 4), (5, 10)]


def test_since_and_bead_filters() -> None:
    since = stats.parse_since("2026-10-15")
    assert (
        run(since=since)["sessions"] == 6
        and run(since=stats.parse_since("2026-11-03"))["sessions"] == 0
    )
    only = run(bead="tst-A")
    assert only["sessions"] == 2 and only["cost"]["total"]["cost_usd"] == 0.75
    assert (
        only["review_rounds"]["passed_in_round"]["1"] == 1 and only["rulings"]["not_blocking"] == 1
    )
    assert only["rate_limits"]["count"] == 0


def test_an_empty_data_set_gives_zeros_not_errors() -> None:
    data = run([], [])
    assert data["sessions"] == 0 and data["cost"]["total"] == {
        "sessions": 0,
        "cost_usd": 0,
        "unknown": 0,
    }
    assert data["turns"] == {} and data["overruled"]["percent"] == 0.0
    assert data["rate_limits"]["wait_seconds"] == 0
    assert stats.render(data) == "No sessions or events recorded yet."


def test_the_text_report_labels_every_money_figure_est_and_names_unknowns() -> None:
    text = stats.render(run())
    assert "$2.15 est." in text and "1 unknown" in text
    for line in text.splitlines():
        if "$" in line:
            assert "est." in line, line
    assert "50.0%" in text and "round 3+: 1" in text and "standard -> hard x2" in text
    assert "not counted as sessions" in text and "1h30m" in text


def test_a_bad_since_is_a_usage_error(project: Project) -> None:
    result = stats.stats(project, since="last week")
    assert not result.ok and result.code == 2


def test_stats_on_a_project_with_no_files(project: Project) -> None:
    result = stats.stats(project)
    assert result.ok and result.message == "No sessions or events recorded yet."
    assert result.data["filters"] == {"since": None, "bead": None}


def test_stats_reads_the_projects_files_through_the_command(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys, observability
) -> None:
    for row in SESSIONS:
        append_jsonl(project.store.sessions_path, row)
    for row in EVENTS:
        append_jsonl(project.store.events_path, row)
    monkeypatch.setattr("forge.cli._project", lambda args: project)
    assert cli.main(["stats", "--bead", "tst-A"]) == 0
    assert "Sessions: 2" in capsys.readouterr().out
    assert cli.main(["stats", "--json", "--since", "2026-10-15"]) == 0
    obj = json.loads(capsys.readouterr().out)
    assert obj["ok"] is True and obj["sessions"] == 6 and obj["filters"]["since"] == "2026-10-15"
    assert cli.main(["stats", "--json"]) == 0
    json.loads(capsys.readouterr().out)
    assert cli.main(["stats", "--since", "soon"]) == 2


def test_empty_command_output_is_valid_json(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys, observability
) -> None:
    monkeypatch.setattr("forge.cli._project", lambda args: project)
    assert cli.main(["stats", "--json"]) == 0
    obj = json.loads(capsys.readouterr().out)
    assert obj["sessions"] == 0 and obj["outcomes"]["ok"] == 0


# ---- real data -----------------------------------------------------------------------


def test_stats_of_a_real_run_with_a_returned_review(h: Harness) -> None:
    bead = h.bead()
    h.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": [*code(), {"result": {"cost": 0.40, "turns": 10}}]},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge", "n": 1}, "steps": rule(("r1-1", "blocks"))},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"commit": {"path": "hello.txt", "text": "hello, world\n", "message": "fix"}},
                {"run": HANDOFF},
                {"result": {"cost": 0.30, "turns": 6}},
            ],
        },
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )  # fmt: skip
    h.run()
    data = stats.stats(h.project).data
    assert data["sessions"] == 5 and data["outcomes"]["ok"] == 5
    assert data["cost"]["by_bead"][bead.id]["sessions"] == 5
    assert data["cost"]["by_role"]["coder"]["cost_usd"] == 0.7
    assert data["turns"]["coder"]["max"] == 10
    assert data["review_rounds"]["passed_in_round"] == {"1": 0, "2": 1, "3+": 0}
    assert data["review_rounds"]["returns"] == 1
    assert data["rulings"]["blocks"] == 1
    assert data["findings"]["proposed"] == 1
    assert data["promotions"]["count"] == 1 and "standard -> hard" in data["promotions"]["by_tier"]
    assert data["overruled"]["decisions"] == 0
    json.dumps(data)
