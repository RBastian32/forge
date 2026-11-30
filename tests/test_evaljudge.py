"""`forge eval judge` on a fake judge: the data, the prompt, the cap, the report."""

from __future__ import annotations

import json
from pathlib import Path

from forge import evaljudge
from forge.config import Config
from forge.evaljudge import Outcome, Report, build_prompt, load_cases

from conftest import FakeEngines


def rulings(**by_id: str) -> list[dict]:
    return [
        {
            "result": {
                "cost": 0.2,
                "structured": {
                    "rulings": [
                        {"id": i, "ruling": r, "reason": f"because {r}"} for i, r in by_id.items()
                    ],
                    "question": "",
                },
            }
        }
    ]


def test_the_labels_match_the_evidence_and_cover_both_kinds() -> None:
    cases = load_cases()
    total = sum(len(c.findings) for c in cases)
    expected = [e for c in cases for e in c.expected.values()]
    assert (len(cases), total) == (20, 56)
    assert expected.count("blocks") == 27 and expected.count("not_blocking") == 29
    first = cases[0]
    assert first.bead == "sbx-6ja.47" and [f.id for f in first.findings] == ["e1", "e2", "e3", "e4"]
    assert all(f.proposed and f.severity == "P0" for f in first.findings)
    assert first.findings[1].file.endswith("nfl_next.py") and first.findings[1].line == 197
    assert first.decisions["e1"].startswith("accept as is")


def test_labels_out_of_step_with_the_evidence_are_refused(tmp_path: Path) -> None:
    import pytest

    source = evaljudge.default_data_dir()
    (tmp_path / evaljudge.DATA_NAME).write_text((source / evaljudge.DATA_NAME).read_text())
    rows = (source / evaljudge.LABELS_NAME).read_text().splitlines()
    broken = json.loads(rows[0])
    broken["starts"] = "something else entirely"
    (tmp_path / evaljudge.LABELS_NAME).write_text(json.dumps(broken) + "\n")
    with pytest.raises(ValueError, match="out of step"):
        load_cases(tmp_path)


def test_the_prompt_has_the_findings_the_precedents_and_the_live_judge_prompt() -> None:
    case = load_cases()[0]
    text = build_prompt(case, "- Extreme frame rates are not blocking.", "sam")
    assert "- Bead: `sbx-6ja.47`" in text
    assert "**e1** [P0]" in text and "**e4** [P0]" in text
    assert "## Precedents\n\n- Extreme frame rates are not blocking." in text
    assert "# Your role: judge" in text and "reach sam" in text and "{human}" not in text
    assert "Only the title of this bead is on record" in text


def test_specs_from_a_tracker_replace_the_title_only_note(
    cfg: Config, engines: FakeEngines
) -> None:
    from forge.beads import Bead

    asked: list[str] = []

    def show(bead_id: str) -> Bead:
        asked.append(bead_id)
        if bead_id != "sbx-6ja.47":
            raise LookupError(bead_id)  # the tracker does not have the others
        return Bead(
            id=bead_id,
            title="M5 polish",
            description="Polish the standings screen.",
            acceptance="1. The scroll is smooth at 20 FPS.",
        )

    result = evaljudge.run(cfg, dry_run=True, limit=2, show=show)
    assert asked == ["sbx-6ja.47", "sbx-6ja.37"]
    assert "full spec for 1 of 2 beads" in result.message
    assert "### Acceptance criteria\n1. The scroll is smooth at 20 FPS." in result.message
    assert "Only the title of this bead is on record" not in result.message
    # a bead the tracker lacks keeps the title-only note
    cases = load_cases()[:2]
    assert evaljudge.add_specs(cases, show) == 1
    assert "Only the title" in build_prompt(cases[1], "", "sam")
    assert engines.calls() == []


def test_a_dry_run_calls_no_model(cfg: Config, engines: FakeEngines) -> None:
    result = evaljudge.run(cfg, dry_run=True, max_usd=1.0)
    assert result.ok and "Nothing was run." in result.message
    assert "20 beads, 56 labelled findings" in result.message
    assert engines.calls() == []


def test_a_run_compares_rulings_with_the_humans_decisions(
    cfg: Config, engines: FakeEngines
) -> None:
    engines.plan(
        # sbx-6ja.47: the human accepted all four; this judge blocks one of them
        {
            "match": {"bead": "sbx-6ja.47"},
            "steps": rulings(e1="not_blocking", e2="follow_up", e3="blocks", e4="not_blocking"),
        },
        # sbx-6ja.37: e1-e3 were "fix", e4-e7 were accepted
        {
            "match": {"bead": "sbx-6ja.37"},
            "steps": rulings(
                e1="blocks",
                e2="blocks",
                e3="not_blocking",
                e4="not_blocking",
                e5="spec_question",
                e6="not_blocking",
            ),
        },
    )
    result = evaljudge.run(cfg, limit=2, max_usd=5.0)
    assert result.ok, result.message
    data = result.data
    assert (data["findings"], data["ruled"], data["no_ruling"]) == (11, 10, 1)
    assert data["agree"] == 7  # 3 of sbx-6ja.47; e1, e2, e4, e6 of sbx-6ja.37
    assert data["human_said_fix"] == 3 and data["judge_blocked_those"] == 2
    assert data["human_accepted"] == 7 and data["judge_let_those_pass"] == 5
    assert data["spec_questions"] == 1 and data["sessions"] == 2
    assert data["cost_usd"] == 0.4
    text = result.message
    assert "Agreement with the human: 7 of 10 findings (70%)" in text
    assert "- sbx-6ja.47 e3: the human: not_blocking (accept as is; tracked in sbx-6ja.49)" in text
    assert "this figure flatters the judge" in text
    saved = json.loads(Path(data["file"]).read_text())
    assert len(saved["outcomes"]) == 11 and saved["outcomes"][0]["agrees"] is True
    # the judge ran on the configured route, with a schema and a per-session cap
    argv = engines.calls()[0]["argv"]
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.5"
    assert "rulings" in json.loads(argv[argv.index("--json-schema") + 1])["properties"]
    assert engines.calls()[0]["env"]["FORGE_ROLE"] == "judge"


def test_the_spend_cap_stops_new_sessions(cfg: Config, engines: FakeEngines) -> None:
    engines.plan({"steps": rulings(e1="blocks")})  # every session costs 0.20
    result = evaljudge.run(cfg, max_usd=0.5, per_session_usd=0.25)
    assert result.data["sessions"] == 3  # 0.2, 0.4, 0.6 >= cap: the 4th is not started
    assert len(result.data["skipped_beads"]) == 17
    assert "Not run (spend cap reached): 17 beads" in result.message
    last = engines.calls()[2]["argv"]
    assert float(last[last.index("--max-budget-usd") + 1]) <= 0.25


def test_precedents_can_be_left_out(cfg: Config, engines: FakeEngines) -> None:
    engines.plan({"steps": rulings(e1="blocks")})
    result = evaljudge.run(cfg, limit=1, precedents_from="none")
    assert "## Precedents\n\n(none)" in engines.calls()[0]["argv"][1]
    assert "flatters" not in result.message and result.data["precedents"] == "none"


def test_follow_up_counts_as_letting_it_pass() -> None:
    report = Report(
        outcomes=[
            Outcome("b", "e1", "t", "not_blocking", "follow_up"),
            Outcome("b", "e2", "t", "blocks", "follow_up"),
            Outcome("b", "e3", "t", "blocks", ""),
        ]
    )
    s = report.summary()
    assert (s["agree"], s["ruled"], s["no_ruling"]) == (1, 2, 1)


def test_it_runs_outside_a_project() -> None:
    cfg = evaljudge.fallback_config()
    assert cfg.routing.judge.model == "claude-opus-5-5"
    assert evaljudge.run(cfg, dry_run=True).ok


def saved(tmp_path: Path, name: str, rulings: dict[str, str], judge: str = "j") -> Path:
    """A saved result: finding id -> ruling; ids starting with f are ones the human said fix."""
    outcomes = []
    for key, ruling in rulings.items():
        expected = "blocks" if key.startswith("f") else "not_blocking"
        agrees = ruling == "blocks" if expected == "blocks" else ruling != "blocks"
        outcomes.append(
            {"bead": "b", "finding": key, "expected": expected, "ruling": ruling, "agrees": agrees}
        )
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"judge": judge, "outcomes": outcomes}))
    return path


def test_kappa_is_zero_for_a_judge_that_never_blocks() -> None:
    never = [(True, False)] * 5 + [(False, False)] * 5
    assert evaljudge.kappa(never) == 0.0
    assert evaljudge.kappa([(True, True), (False, False)] * 4) == 1.0
    assert evaljudge.kappa([]) == 0.0


def test_the_report_shows_kappa_and_how_many_blocks_the_human_wanted(
    cfg: Config, engines: FakeEngines
) -> None:
    engines.plan(
        {
            "match": {"bead": "sbx-6ja.47"},  # the human accepted all four
            "steps": rulings(e1="blocks", e2="not_blocking", e3="not_blocking", e4="follow_up"),
        }
    )
    result = evaljudge.run(cfg, limit=1)
    assert (result.data["blocks"], result.data["blocks_the_human_wanted"]) == (1, 0)
    assert "of the 1 findings the judge blocked, the human wanted 0 fixed" in result.message
    assert "kappa 0.0" in result.message


def test_another_model_can_sit_in_the_judges_seat(cfg: Config, engines: FakeEngines) -> None:
    from forge import routes

    engines.plan({"steps": rulings(e1="blocks")})
    result = evaljudge.run(cfg, limit=1, judge=routes.parse_spec("sonnet-low", "judge"))
    argv = engines.calls()[0]["argv"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert argv[argv.index("--effort") + 1] == "low"
    assert result.data["judge"] == "cc/claude-sonnet-5-5"


def test_compare_counts_the_findings_only_one_judge_got_right(tmp_path: Path) -> None:
    a = saved(tmp_path, "a", {"f1": "blocks", "f2": "blocks", "a1": "not_blocking", "a2": "blocks"})
    b = saved(tmp_path, "b", {"f1": "blocks", "f2": "follow_up", "a1": "blocks", "a2": "blocks"})
    result = evaljudge.compare(a, b)
    assert result.ok and result.data["findings"] == 4
    assert (result.data["both_right"], result.data["only_a"], result.data["only_b"]) == (1, 2, 0)
    assert result.data["p"] == 0.5 and "could easily be chance" in result.message
    assert evaljudge.mcnemar(0, 10) == 0.002 and evaljudge.mcnemar(0, 0) == 1.0
    assert not evaljudge.compare(a, tmp_path / "missing.json").ok


def test_a_panel_acts_only_where_every_judge_agrees(tmp_path: Path) -> None:
    one = saved(
        tmp_path, "1", {"f1": "blocks", "f2": "blocks", "a1": "not_blocking", "a2": "blocks"}
    )
    two = saved(
        tmp_path, "2", {"f1": "blocks", "f2": "follow_up", "a1": "follow_up", "a2": "blocks"}
    )
    three = saved(
        tmp_path, "3", {"f1": "blocks", "f2": "blocks", "a1": "not_blocking", "a2": "spec_question"}
    )
    data = evaljudge.panel([one, two, three]).data
    # f1: all block (right). f2: split, held. a1: all pass (right). a2: one asks, held.
    assert (data["acted"], data["held"]) == (2, 2)
    assert (data["held_fix"], data["held_accept"]) == (1, 1)
    assert data["agree_when_acting"] == 2 and data["kappa"] == 1.0
    assert (data["blocks"], data["blocks_the_human_wanted"]) == (1, 1)
    assert (data["passes"], data["passes_the_human_wanted_fixed"]) == (1, 0)
    assert not evaljudge.panel([one]).ok
