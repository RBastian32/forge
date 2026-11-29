from __future__ import annotations

from pathlib import Path

import pytest

from forge import findings
from forge.findings import FindingsError, apply_policy, apply_rulings, parse


def item(**kw) -> dict:
    base = {
        "file": "a.py",
        "line": 10,
        "severity": "P0",
        "title": "Wrong sum",
        "problem": "add(2, 2) returns 5",
        "evidence": "test_add fails",
        "spec": "AC 1",
    }
    return {**base, **kw}


def review(*items: dict, round_no: int = 1) -> findings.Review:
    return parse({"summary": "s", "findings": list(items)}, bead="tst-1", round_no=round_no)


def test_findings_get_ids_by_round_and_position() -> None:
    r = review(item(), item(title="Second"), round_no=2)
    assert [f.id for f in r.findings] == ["r2-1", "r2-2"]
    assert r.findings[0].where() == "a.py:10"
    assert review(item(line=0)).findings[0].where() == "a.py"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "expected a JSON object"),
        ({"summary": "x"}, "'findings' must be a list"),
        ({"findings": ["nope"]}, r"findings\[0\]: expected an object"),
        ({"findings": [item(severity="high")]}, r"findings\[0\].severity: must be P0, P1 or P2"),
        ({"findings": [item(title=" ")]}, r"findings\[0\].title: required"),
        ({"findings": [item(), item(line="ten")]}, r"findings\[1\].line: must be a number"),
    ],
)
def test_unusable_output_is_named_precisely(data, message) -> None:
    with pytest.raises(FindingsError, match=message):
        parse(data, bead="tst-1", round_no=1)


def test_only_p0_with_evidence_and_a_spec_line_is_proposed() -> None:
    r = apply_policy(
        review(
            item(),
            item(severity="P1"),
            item(severity="P2"),
            item(evidence=""),
            item(spec=""),
        ),
        None,
        None,
    )
    assert [f.proposed for f in r.findings] == [True, False, False, False, False]
    assert [f.severity for f in r.findings] == ["P0", "P1", "P2", "P1", "P1"]
    assert "no evidence" in r.findings[3].demoted and "no spec line" in r.findings[4].demoted
    assert r.findings[3].reported_severity == "P0"


def judged_first_round() -> findings.Review:
    first = apply_policy(review(item(), item(title="Other", line=50)), None, None)
    apply_rulings(
        first,
        {
            "rulings": [
                {"id": "r1-1", "ruling": "blocks", "reason": "breaks AC 1"},
                {"id": "r1-2", "ruling": "not_blocking", "reason": "out of range"},
            ]
        },
    )
    return first


def test_round_two_may_block_only_on_unfixed_or_changed_lines() -> None:
    first = judged_first_round()
    changed = {"a.py": [(10, 12)], "new.py": [(1, 30)]}
    second = apply_policy(
        review(
            item(kind="unfixed", refers_to="r1-1", title="still wrong"),
            item(refers_to="r1-2", title="the one the judge dismissed"),
            item(file="a.py", line=11, title="the fix broke this"),
            item(file="a.py", line=200, title="far from the fix"),
            item(file="new.py", line=0, title="in a file the fix touched"),
            item(file="elsewhere.py", line=3, title="brand new"),
            item(refers_to="r9-9", file="zzz.py", title="refers to nothing"),
            round_no=2,
        ),
        first,
        changed,
    )
    got = {f.title: f for f in second.findings}
    assert got["still wrong"].proposed and got["still wrong"].kind == "unfixed"
    assert not got["the one the judge dismissed"].proposed
    assert "was not a blocking finding" in got["the one the judge dismissed"].demoted
    assert got["the fix broke this"].proposed and got["the fix broke this"].kind == "regression"
    assert not got["far from the fix"].proposed
    assert got["in a file the fix touched"].proposed
    assert not got["brand new"].proposed and "new in a later round" in got["brand new"].demoted
    assert "not a finding of the previous review" in got["refers to nothing"].demoted


def test_a_finding_the_judge_skipped_stays_blocking() -> None:
    r = apply_policy(review(item(), item(title="Second")), None, None)
    apply_rulings(r, {"rulings": [{"id": "r1-2", "ruling": "follow_up", "reason": "later"}]})
    assert r.judged
    assert (r.findings[0].ruling, r.findings[1].ruling) == ("blocks", "follow_up")
    assert "gave no ruling" in r.findings[0].ruling_reason
    assert [f.id for f in r.blocking()] == ["r1-1"]
    with pytest.raises(FindingsError):
        apply_rulings(r, {"verdict": "fine"})


def test_an_unknown_ruling_counts_as_blocks() -> None:
    r = apply_policy(review(item()), None, None)
    apply_rulings(r, {"rulings": [{"id": "r1-1", "ruling": "maybe", "reason": "?"}]})
    assert r.findings[0].ruling == "blocks"


def test_reviews_round_trip_through_disk_and_feed_the_non_blocking_list(tmp_path: Path) -> None:
    first = judged_first_round()
    first.head, first.base = "abc", "main"
    findings.save(tmp_path, first)
    again = findings.load(tmp_path, 1)
    assert again is not None and again.head == "abc" and again.findings[0].blocks
    assert findings.load(tmp_path, 2) is None
    second = apply_policy(review(item(severity="P2", title="tiny"), round_no=2), first, {})
    findings.save(tmp_path, second)
    assert [r.round for r in findings.load_all(tmp_path)] == [1, 2]
    assert findings.latest(tmp_path).round == 2  # type: ignore[union-attr]
    assert findings.latest(tmp_path, before=2).round == 1  # type: ignore[union-attr]
    listed = [f.id for f in findings.non_blocking_list(tmp_path)]
    assert listed == ["r1-2", "r2-1"]  # the blocking one is not on the list


def test_render_shows_what_a_coder_or_human_needs() -> None:
    first = judged_first_round()
    text = findings.render(first.findings)
    assert "- **r1-1** [P0] `a.py:10`: Wrong sum" in text
    assert "  - Problem: add(2, 2) returns 5" in text and "  - Evidence: test_add fails" in text
    assert "  - Ruling (blocks): breaks AC 1" in text
    assert findings.render(first.findings, detail=False).count("\n") == 1


def test_the_schemas_require_every_key_so_strict_engines_accept_them() -> None:
    def check(schema: dict) -> None:
        if schema.get("type") == "object":
            assert schema.get("additionalProperties") is False
            assert sorted(schema["required"]) == sorted(schema["properties"])
            for sub in schema["properties"].values():
                check(sub)
        elif schema.get("type") == "array":
            check(schema["items"])

    check(findings.REVIEW_SCHEMA)
    check(findings.RULINGS_SCHEMA)


def test_an_id_borrowed_for_a_finding_in_another_file_does_not_count_as_unfixed() -> None:
    first = judged_first_round()
    second = apply_policy(
        review(
            item(file="totally_other.py", line=900, refers_to="r1-1", title="borrowed id"),
            round_no=2,
        ),
        first,
        {"a.py": [(10, 12)]},
    )
    (f,) = second.findings
    assert not f.proposed and f.refers_to == "" and "new in a later round" in f.demoted


def test_a_follow_up_ruling_without_a_bead_stays_on_the_list(tmp_path: Path) -> None:
    r = apply_policy(review(item()), None, None)
    apply_rulings(r, {"rulings": [{"id": "r1-1", "ruling": "follow_up", "reason": "later"}]})
    findings.save(tmp_path, r)
    assert [f.id for f in findings.non_blocking_list(tmp_path)] == ["r1-1"]
    r.findings[0].follow_up = "tst-9"
    findings.save(tmp_path, r)
    assert findings.non_blocking_list(tmp_path) == []


def test_a_superseded_review_is_set_aside_not_deleted(tmp_path: Path) -> None:
    findings.save(tmp_path, judged_first_round())
    assert findings.supersede(tmp_path, 1) is True
    assert findings.load(tmp_path, 1) is None and findings.load_all(tmp_path) == []
    assert len(list(tmp_path.glob("superseded-r1-*.json"))) == 1
    assert findings.supersede(tmp_path, 1) is False
