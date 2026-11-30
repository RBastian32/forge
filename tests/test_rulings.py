"""The past findings the human ruled on, and the lookup the judge is shown."""

from __future__ import annotations

import json
from pathlib import Path

from forge import evaljudge, rulings
from forge.api import Project
from forge.rulings import ACCEPT, FIX, Ruling


def row(bead: str, text: str, ruling: str, n: str = "r1-1", **kw: str) -> Ruling:
    return Ruling(bead=bead, finding=n, text=text, ruling=ruling, **kw)


POOL = [
    row("tst-1", "The serial write ignores a short write count on Windows", FIX, file="link.py"),
    row("tst-2", "A 24x12 canvas clips the standings row", ACCEPT, words="nobody uses that size"),
    row("tst-3", "The decoder waits forever on a bad CRC header", FIX, file="protocol.py"),
    row("tst-4", "Countdown text overlaps on a 21x16 canvas", ACCEPT),
]


def test_the_nearest_rulings_are_the_ones_about_the_same_thing() -> None:
    found = rulings.nearest(POOL, "decoder hangs when the CRC of a header is bad", k=2)
    assert found[0][1].bead == "tst-3" and found[0][0] > 0
    sizes = rulings.nearest(POOL, "text is clipped on an unusual canvas", k=4)
    assert {r.bead for _, r in sizes} == {"tst-2", "tst-4"}  # nothing unrelated is returned
    assert rulings.nearest(POOL, "completely different words here") == []
    assert rulings.nearest([], "anything") == []


def test_a_beads_own_rulings_can_be_left_out() -> None:
    found = rulings.nearest(POOL, "decoder waits on a bad CRC header", exclude_bead="tst-3")
    assert "tst-3" not in {r.bead for _, r in found}


def test_the_section_for_the_judge_shows_the_ruling_and_the_humans_words() -> None:
    text = rulings.render_rows(POOL, ["standings row is clipped on a small canvas"], human="sam")
    assert text.startswith("## How sam ruled on the most similar past findings")
    assert "**ACCEPTED AS IT IS** (tst-2): A 24x12 canvas clips the standings row" in text
    assert 'sam said: "nobody uses that size"' in text
    assert rulings.render_rows(POOL, ["zzz qqq"], human="sam") == ""


def test_rulings_are_stored_once_and_read_back(project: Project) -> None:
    cfg = project.cfg
    assert rulings.load(cfg) == []
    kept = rulings.add(
        cfg, bead="tst-9", finding="r1-2", text="  Lost   reply on suspend ", ruling=FIX,
        words="fix it", file="main.c", source="decide",
    )  # fmt: skip
    assert kept is not None and kept.text == "Lost reply on suspend"
    assert (
        rulings.add(cfg, bead="tst-9", finding="r1-2", text="Lost reply on suspend", ruling=FIX)
        is None
    )
    assert rulings.add(cfg, bead="tst-9", finding="r1-3", text="", ruling=ACCEPT) is None
    assert [r.finding for r in rulings.load(cfg)] == ["r1-2"]
    # in .forge/, not in the state folder: a session cannot write it
    assert rulings.path(cfg).parent == cfg.forge_dir
    try:
        rulings.add(cfg, bead="x", finding="y", text="t", ruling="maybe")
    except ValueError as exc:
        assert "fix" in str(exc)
    else:
        raise AssertionError("a ruling that is neither fix nor accept was stored")


def test_the_shipped_labelled_findings_can_be_imported(project: Project) -> None:
    result = rulings.import_evidence(project.cfg)
    assert result.ok and result.data["added"] == 56
    rows = rulings.load(project.cfg)
    assert sum(r.ruling == FIX for r in rows) == 27 and all(r.source == "import" for r in rows)
    assert rulings.import_evidence(project.cfg).data["added"] == 0  # a second import adds nothing


def test_the_judge_is_shown_similar_rulings_from_the_file(project: Project) -> None:
    from forge import findings, review
    from forge.findings import Finding

    cfg = project.cfg
    rulings.add(cfg, bead="tst-3", finding="r1-1", text=POOL[2].text, ruling=FIX, words="hangs")
    bead = project.tracker.create("T", acceptance="1. a")
    found = Finding(
        id="r1-1", round=1, file="protocol.py", line=3, severity="P0", proposed=True,
        title="Decoder waits", problem="The decoder waits on a header with a bad CRC",
        evidence="ran it", spec="1",
    )  # fmt: skip
    text = review.judge_input(
        project, bead, findings.Review(bead=bead.id, round=1, findings=[found])
    )
    assert "most similar past findings" in text and "**FIX IT** (tst-3)" in text


def test_the_evaluation_never_shows_a_bead_its_own_rulings() -> None:
    cases = evaljudge.load_cases()
    pool = evaljudge.as_rulings(cases)
    assert len(pool) == 56
    for case in cases[:5]:
        shown = evaljudge.similar_for(case, pool, "sam")
        assert f"({case.bead})" not in shown  # the answer is never in the prompt
    prompt = evaljudge.build_prompt(
        cases[0], "", "sam", evaljudge.similar_for(cases[0], pool, "sam")
    )
    assert prompt.index("most similar past findings") < prompt.index("# Your role: judge")


def test_the_precedents_command_lists_and_looks_up_cases(project: Project, tmp_path: Path) -> None:
    import argparse

    cfg = project.cfg
    for r in POOL:
        rulings.add(cfg, bead=r.bead, finding=r.finding, text=r.text, ruling=r.ruling)
    args = argparse.Namespace(action="cases", rule=None, k=6, data=None)
    listed = rulings.handle(args, cfg)
    assert "4 past rulings (2 fix, 2 accept)" in listed.message
    args = argparse.Namespace(
        action="nearest", rule="bad CRC header in the decoder", k=1, data=None
    )
    near = rulings.handle(args, cfg)
    assert near.data["nearest"][0]["bead"] == "tst-3"
    assert json.dumps(near.data)  # plain data, ready for --json
