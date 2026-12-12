"""Project memory is local, review-backed and constrained by the brief budget."""

from dataclasses import replace

import pytest
from test_lessons import finding, run_cli

from forge import brief, contextpack, gitops, lessons
from forge.findings import Review


def learned(
    cfg,
    bead="tst-1",
    file="src/forge/routes.py",
    title="Preserve explicit overrides",
    ruling="blocks",
):
    review = Review(bead=bead, round=1, findings=[finding(file=file, title=title, ruling=ruling)])
    return lessons.record_review(cfg, bead, review)


def limited(cfg, n=1):
    return replace(cfg, lessons=replace(cfg.lessons, max_in_prompt=n))


def test_older_matching_rule_beats_recency_and_generic_overlap(cfg):
    learned(cfg)
    lessons.add(cfg, "Update docs for this change in the project")
    assert "Preserve explicit" in lessons.render(
        limited(cfg), query="Update docs in src/forge/routes.py"
    )
    assert "Preserve explicit" in lessons.render(limited(cfg), query="Broken overrides")
    assert "Update docs" in lessons.render(limited(cfg), query="Something unrelated")
    assert lessons.render(limited(cfg, 0), query="overrides") == ""
    assert not lessons.search(cfg, "the project")


def test_repeated_review_is_idempotent_and_tracks_distinct_tasks_and_paths(cfg):
    learned(cfg)
    learned(cfg)
    learned(cfg, "tst-2", "src/forge/routing.py")
    learned(cfg, "tst-3", title="Unconfirmed advice", ruling="follow_up")
    assert len(lessons.load(cfg)) == 1
    (result,) = lessons.search(cfg, "src/forge/routing.py")
    assert result["tasks"] == 2 and result["number"] == 1
    assert "src/forge/routing.py" in result["files"]
    assert "file" in result["reason"]
    assert not lessons.search(cfg, "Unconfirmed advice")
    learned(cfg, "tst-4", title="Other overrides")
    assert "Preserve explicit" in lessons.search(cfg, "overrides")[0]["rule"]


def test_hand_edits_and_deletion_remove_stale_matches(cfg):
    learned(cfg)
    lessons.path(cfg).write_text("- Validate dates before saving\n")
    assert not lessons.search(cfg, "src/forge/routes.py")
    assert lessons.search(cfg, "dates")[0]["number"] == 1
    assert lessons.remove(cfg, 1)
    assert lessons.search(cfg, "dates") == []


def test_search_cli_is_read_only_and_works_with_legacy_lessons(repo, cfg):
    lessons.add(cfg, "Validate duplicate criteria", source="human")
    original = lessons.path(cfg).read_bytes()
    response = run_cli(repo, "search", "criteria")
    assert (
        response.ok
        and "duplicate" in response.message
        and response.data["matches"][0]["number"] == 1
    )
    assert lessons.path(cfg).read_bytes() == original
    assert not run_cli(repo, "search", "zzznomatch").data["matches"]


@pytest.mark.parametrize("role", ["coder", "tester", "reviewer"])
def test_role_briefs_receive_relevant_file_memory(project, monkeypatch, role):
    project.cfg = replace(limited(project.cfg), context=replace(project.cfg.context, pack=True))
    learned(project.cfg)
    lessons.add(project.cfg, "Do not clip the header")
    b = project.tracker.create("Adjust a setting", acceptance="1. Save the choice")
    monkeypatch.setattr(
        contextpack, "build", lambda *a, **k: contextpack.Pack(files=["src/forge/routes.py"])
    )
    monkeypatch.setattr(gitops, "changed_files", lambda *a, **k: ["src/forge/routes.py"])
    text = brief.build(
        project, b, brief.Context(role=role, worktree=project.cfg.primary, base="main")
    )
    assert "Preserve explicit overrides" in text and "clip the header" not in text


def test_corrupt_optional_index_and_unsafe_paths_do_not_break_briefs(cfg):
    learned(cfg, file="../outside/path.py")
    index = cfg.state_dir / "lesson-sources.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    with index.open("a") as f:
        f.write('{"rule": [],"file": 9}\n{broken')
    assert not lessons.search(cfg, "outside/path.py")
    assert "Preserve explicit" in lessons.render(cfg, query="overrides")


def test_review_limit_keeps_confirmed_lesson(repo, engines):
    from test_dispatcher import finding as block
    from test_dispatcher import harness_with, review_plan, review_with, rule

    h = harness_with(repo, engines, "", replace=("[review]\n", "[review]\nmax_rounds = 1\n"))
    b = h.bead()
    review_plan(
        h,
        {"match": {"role": "reviewer"}, "steps": review_with(block())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
    )
    h.run()
    assert h.show(b.id).loop == "parked"
    assert lessons.load(h.project.cfg)


def test_paths_at_sentence_ends_are_ranked(cfg):
    learned(cfg)
    lessons.add(cfg, "Newer")
    assert "Preserve explicit" in lessons.render(limited(cfg), query="Fix src/forge/routes.py.")


@pytest.mark.parametrize("rulings", [[], [{"id": "r1-1", "ruling": "bad"}]])
def test_missing_rulings_still_block_without_becoming_lessons(cfg, rulings):
    from forge import findings

    review = Review(bead="tst-1", round=1, findings=[finding(proposed=True)])
    findings.apply_rulings(review, {"rulings": rulings})
    findings.save(cfg.state_dir, review)
    saved = findings.load(cfg.state_dir, 1)
    assert saved.blocking()
    assert not lessons.record_review(cfg, "tst-1", saved)
    assert not lessons.load(cfg)


def test_confirmed_block_is_remembered_even_if_another_finding_needs_human_input(
    project, monkeypatch
):
    from forge import findings, review

    b = project.tracker.create("Two findings")
    r = Review(
        bead=b.id,
        round=1,
        judged=True,
        findings=[
            finding(ruling="blocks"),
            finding(id="r1-2", title="Clarify wording", ruling="spec_question"),
        ],
    )
    monkeypatch.setattr(findings, "load", lambda *_: r)
    monkeypatch.setattr(review.actions, "transition", lambda *a, **k: None)
    assert review.conclude_judge(project, b) == "escalated"
    assert len(lessons.load(project.cfg)) == 1


def test_brief_uses_one_snapshot_when_another_review_appends(cfg, monkeypatch):
    snapshots = iter([["first", "second"], ["first", "second", "overrides"]])
    monkeypatch.setattr(lessons, "load", lambda _: next(snapshots))
    assert lessons.select(limited(cfg), query="overrides") == ["second"]
