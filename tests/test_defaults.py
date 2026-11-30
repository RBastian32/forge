"""One bead through the whole flow on the settings forge ships with.

The shared test configuration switches most checks off, so that each test sees
only what it is about. That left the path a real project runs with the fewest
tests, and a real bug slipped through there (a follow-up forge filed could not
be assigned). This file keeps every default: tests written first, the spec
check, a finding that blocks only when a test proves it, a second round
settled by that test, the scheduler, and the push after the merge.

The one change is the command that runs a proving test: the sample project has
no pytest, so its "tests" are shell scripts.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, code, finding, review_with

from forge import config as config_mod
from forge import speccheck
from forge.api import Project
from forge.beads import LABEL_FOLLOW_UP
from forge.testing import MemoryTracker

from conftest import FakeEngines, git

# Passes while hello.txt does not hold the bare word "hello": true on the base,
# false after the coder's first commit, true again after the fix.
REGRESSION = "if grep -qx hello hello.txt 2>/dev/null; then exit 1; fi\n"
ALWAYS_FAILS = "exit 1\n"  # fails on the base too: the change did not cause it
SWITCHED_OFF = ("tests", "spec", "context", "review", "schedule")


@pytest.fixture
def shipped(repo: Path, engines: FakeEngines, tmp_path: Path) -> Harness:
    """A project on forge's own defaults, with a repository to push to."""
    text = (repo / "forge.toml").read_text()
    for section in SWITCHED_OFF:  # drop what the shared configuration turns off
        text, n = re.subn(rf"(?ms)^\[{section}\]\n.*?(?=^\[|^#|\Z)", "", text)
        assert n == 1, section
    (repo / "forge.toml").write_text(text + '\n[review]\nrepro_command = "sh {file}"\n')
    git(repo, "commit", "-q", "--allow-empty", "-am", "the shipped defaults")
    cfg = config_mod.load(repo / "forge.toml")
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(cfg.primary, "remote", "add", "origin", str(bare))
    path = cfg.primary / ".beads" / "fake.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return Harness(Project.for_config(cfg, tracker=MemoryTracker(path=path)), engines)


def test_the_defaults_are_the_ones_under_test(shipped: Harness) -> None:
    cfg = shipped.project.cfg
    assert list(cfg.tests.tester) == ["standard", "hard"]
    assert cfg.spec.check == "require" and cfg.review.require_repro == "require"
    assert cfg.review.promote_after == 2 and cfg.schedule.balance and cfg.schedule.cross_check
    assert cfg.ship.push is True
    assert cfg.routing.ladder == "haiku"  # a cheaper first try, since the measurement


def test_the_cheap_first_try_does_not_pull_work_back_from_another_subscription(
    shipped: Harness,
) -> None:
    from forge.config import Route
    from forge.dispatcher import Job
    from forge.routing import Choice

    h = shipped
    bead = h.project.tracker.create("T", assignee="Ralph", labels=["tier:standard"])
    h.project.store.set_bead_state(bead.id, tests_by="claude")
    d = h.dispatcher()
    job = Job("code", "coder", bead, "standard")
    # the scheduler chose Codex to spread the load: it stays there
    away = Choice(Route(engine="codex", model="", effort="medium"), "balance", provider="codex")
    assert d.cheap_first(job, away) is away
    # the coder would be Sonnet: Haiku gets the first try
    home = Choice(
        Route(engine="claude", model="claude-sonnet-5-5", effort="medium"), "config",
        provider="claude",
    )  # fmt: skip
    first = d.cheap_first(job, home)
    assert first.source == "ladder" and first.route.model == "claude-haiku-5-5"
    assert first.wanted is home.route
    # after a failed try the bead is on the tier's own coder
    h.project.store.set_bead_state(bead.id, rung="up")
    assert d.cheap_first(job, home) is home


def test_a_bead_on_the_shipped_defaults_from_assignment_to_github(shipped: Harness) -> None:
    h = shipped
    bead = h.project.tracker.create(
        "Add a greeting",
        description="Write hello.txt with a greeting. Supported: one line of ASCII text.",
        acceptance="1. hello.txt holds the line: hello, world",
        labels=["tier:standard"],
    )
    assert speccheck.assign(h.project, bead.id).ok  # the spec check is on
    proof = {"run": ["sh", "-c", f"printf '%s' '{REGRESSION}' > check.sh"]}
    old = {"run": ["sh", "-c", f"printf '%s' '{ALWAYS_FAILS}' > old.sh"]}
    found = [
        finding(repro_file="check.sh"),
        finding(repro_file="old.sh", title="An older crash", problem="It was there before."),
    ]
    h.engines.plan(
        {
            "match": {"role": "tester"},
            "steps": [{"commit": {"path": "tests/t.sh", "text": "exit 0\n", "message": "tests"}}],
        },
        {"match": {"role": "coder", "n": 1}, "steps": code()},
        {"match": {"role": "reviewer", "n": 1}, "steps": [proof, old, *review_with(*found)]},
        {
            "match": {"role": "coder", "n": 2},
            "steps": [
                {"commit": {"path": "hello.txt", "text": "hello, world\n", "message": "fix"}},
                {"run": HANDOFF},
            ],
        },
    )
    h.run(merge=True)
    got = h.show(bead.id)
    assert got.loop == "accept", h.log()
    # the tests came first; one review; the second round needed no reviewer and no judge
    assert [s["role"] for s in h.sessions()] == ["tester", "coder", "reviewer", "coder"]
    assert got.tier == "standard"  # one failed round does not move a bead up
    assert h.project.store.bead_state(bead.id)["tests_by"]
    proofs = {e["id"]: (e["here"], e["base"], e["ruling"]) for e in h.events("repro")}
    assert proofs == {
        "r1-1": ("fails", "passes", "blocks"),
        "r1-2": ("fails", "fails", "follow_up"),
    }
    assert h.events("repro_round")[0]["failing"] == 0
    # merged, and pushed to the project's repository
    primary = h.project.cfg.primary
    assert (primary / "hello.txt").read_text() == "hello, world\n"
    remote = h.project.cfg.primary.parent / "remote.git"
    assert git(remote, "rev-parse", "main") == git(primary, "rev-parse", "main")
    assert h.events("push")[0]["ok"] is True
    # the older defect became a follow-up that forge's own check accepts
    (filed,) = h.project.tracker.list(labels=[LABEL_FOLLOW_UP])
    assert filed.title == "An older crash" and not filed.assignee
    assert speccheck.check(filed).ok, speccheck.check(filed).problems
    assert "exit 1" in filed.description  # it carries the test that proved it
    assert speccheck.assign(h.project, filed.id).ok
