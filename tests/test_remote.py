"""pr mode against a fake gh, a fake ssh and a local bare repository as origin."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from test_dispatcher import HANDOFF, Harness, finding, review_with, rule

from forge import config as config_mod
from forge import remote
from forge.api import Project
from forge.remote import NotAllowed, RemoteError, check_allowed, pin_account, ssh_target
from forge.testing import MemoryTracker

from conftest import FakeEngines, git, write_script


class Hub:
    def __init__(self, root: Path) -> None:
        self.root = root

    def state(self) -> dict:
        return json.loads((self.root / "state.json").read_text())

    def calls(self) -> list[dict]:
        path = self.root / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def pr(self, number: int = 1) -> dict:
        return self.state()["prs"][str(number)]

    def set(self, number: int, **fields) -> None:
        state = self.state()
        state["prs"][str(number)].update(fields)
        (self.root / "state.json").write_text(json.dumps(state))


@pytest.fixture
def hub(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Hub:
    root = tmp_path / "gh"
    monkeypatch.setenv("FAKE_GH_DIR", str(root))
    monkeypatch.setenv("FAKE_GH_ACCOUNTS", "octo")
    write_script(fake_bin / "gh", "import fakegh\nsys.exit(fakegh.main(sys.argv[1:]))\n")
    write_script(fake_bin / "ssh", "import fakegh\nsys.exit(fakegh.ssh(sys.argv[1:]))\n")
    return Hub(root)


@pytest.fixture
def pr(repo: Path, engines: FakeEngines, hub: Hub, tmp_path: Path) -> Harness:
    """A pr-mode project whose origin is a local bare repository."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    text = (
        (repo / "forge.toml")
        .read_text()
        .replace('mode = "local"', 'mode = "pr"\ngithub_account = "octo"')
    )
    (repo / "forge.toml").write_text(text)
    git(repo, "commit", "-qam", "pr mode")
    git(repo, "push", "-q", "origin", "main")
    cfg = config_mod.load(repo / "forge.toml")
    path = cfg.primary / ".beads" / "fake.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return Harness(Project.for_config(cfg, tracker=MemoryTracker(path=path)), engines)


def coder_steps(text: str = "hello\n") -> list[dict]:
    return [
        {"commit": {"path": "hello.txt", "text": text, "message": "[bead] greeting"}},
        {"run": HANDOFF},
    ]


# ---- the account -----------------------------------------------------------------------


def test_the_allow_list_is_the_only_gate() -> None:
    check_allowed("coder", "pr-create")
    check_allowed("reviewer", "pr-comment")
    for role, action in (
        ("reviewer", "push-branch"),
        ("coder", "pr-comment"),
        ("coder", "pr-merge"),
        ("reviewer", "pr-approve"),
        ("judge", "pr-view"),
    ):
        with pytest.raises(NotAllowed):
            check_allowed(role, action)


def test_ssh_targets() -> None:
    assert ssh_target("git@github.com:octo/demo.git") == ("github.com", "")
    assert ssh_target("ssh://git@ssh.github.com:443/octo/demo.git") == ("ssh.github.com", "443")
    assert ssh_target("https://github.com/octo/demo.git") is None
    assert ssh_target("/tmp/origin.git") is None


def test_the_account_must_have_a_token(pr: Harness, monkeypatch) -> None:
    assert pin_account(pr.project.cfg) == "token-of-octo"
    monkeypatch.setenv("FAKE_GH_ACCOUNTS", "someone-else")
    with pytest.raises(RemoteError, match="gh has no token for the GitHub account octo"):
        pin_account(pr.project.cfg)


def test_an_ssh_origin_must_greet_the_same_account(pr: Harness, hub: Hub, monkeypatch) -> None:
    cfg = pr.project.cfg
    git(cfg.primary, "remote", "set-url", "origin", "git@github.com:octo/demo.git")
    monkeypatch.setenv("FAKE_SSH_ACCOUNT", "mallory")
    with pytest.raises(
        RemoteError, match="over SSH as 'mallory', but ship.github_account is 'octo'"
    ):
        pin_account(cfg)
    monkeypatch.setenv("FAKE_SSH_ACCOUNT", "octo")
    assert pin_account(cfg) == "token-of-octo"
    git(cfg.primary, "remote", "set-url", "origin", "ssh://git@ssh.github.com:443/octo/demo.git")
    pin_account(cfg)
    last = json.loads((hub.root / "ssh.jsonl").read_text().splitlines()[-1])
    assert last[-1] == "git@ssh.github.com" and last[last.index("-p") + 1] == "443"


def test_forge_run_stops_before_any_session_when_the_account_is_wrong(
    pr: Harness, monkeypatch
) -> None:
    pr.bead()
    monkeypatch.setenv("FAKE_GH_ACCOUNTS", "")
    with pytest.raises(RemoteError):
        pr.dispatcher().run(once=True)
    assert pr.engines.calls() == []


def test_local_mode_calls_neither_gh_nor_ssh(repo: Path, engines: FakeEngines, hub: Hub) -> None:
    from test_dispatcher import harness_with

    h = harness_with(repo, engines, "")
    h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": coder_steps()})
    h.run(max_sessions=1)
    assert hub.calls() == [] and not (hub.root / "ssh.jsonl").exists()


# ---- the flow ----------------------------------------------------------------------------


def test_a_handed_off_bead_is_pushed_and_gets_a_pull_request(pr: Harness, hub: Hub) -> None:
    bead = pr.bead(acceptance="1. prints hello\n2. exits 0")
    pr.engines.plan({"match": {"role": "coder"}, "steps": coder_steps()})
    pr.run(max_sessions=1)
    cfg = pr.project.cfg
    branch = f"feat/add-a-greeting-{bead.id}"
    origin = Path(git(cfg.primary, "remote", "get-url", "origin"))
    assert git(origin, "rev-parse", branch) == git(cfg.primary, "rev-parse", branch)
    made = hub.pr()
    assert made["branch"] == branch and made["title"] == f"Add a greeting [{bead.id}]"
    body = made["body"]
    assert body.startswith(f"Bead: {bead.id}\n\n## Summary\n\nAdds the greeting.\n")
    assert "## Changes\n\n- `hello.txt`" in body
    assert "## Acceptance criteria\n\n- [ ] 1. prints hello\n- [ ] 2. exits 0" in body
    create = next(c for c in hub.calls() if c["argv"][:2] == ["pr", "create"])
    assert create["token"] == "token-of-octo"  # acts as the pinned account
    assert "--body-file" in create["argv"] and "--body" not in create["argv"]
    assert "Pull request opened: https://github.com/octo/demo/pull/1" in pr.show(bead.id).notes
    # the session itself had no token and ran no gh
    assert all("GH_TOKEN" not in c["env"] for c in pr.engines.calls())


def test_a_passed_review_is_posted_and_the_bead_waits_for_the_human(pr: Harness, hub: Hub) -> None:
    bead = pr.bead()
    review = {
        "summary": "Does what the bead asks.",
        "acceptance": [{"criterion": "1", "outcome": "verified", "evidence": "test_hello | ok"}],
        "findings": [finding(severity="P2", title="Odd on a 24x12 canvas")],
    }
    pr.engines.plan(
        {"match": {"role": "coder"}, "steps": coder_steps()},
        {"match": {"role": "reviewer"}, "steps": [{"result": {"structured": review}}]},
    )
    pr.run()
    got = pr.show(bead.id)
    assert (got.loop, got.assignee, got.status) == ("merge", "sam", "in_progress")
    (comment,) = hub.pr()["comments"]
    assert comment.startswith("## Review by Alice: passed (round 1)\n")
    assert "1 findings (0 blocking). Gate: passed on `" in comment
    assert "### Blocking findings" not in comment
    assert "### Non-blocking findings\n\n- [P2] `hello.txt:1`: Odd on a 24x12 canvas" in comment
    assert (
        "| # | Outcome | Evidence |" in comment
        and "| 1 | verified | test_hello \\| ok |" in comment
    )
    assert comment.index("### Non-blocking findings") < comment.index("### Acceptance evidence")
    pr.run()  # nothing new: no second comment, no second pull request
    assert len(hub.pr()["comments"]) == 1 and len(hub.state()["prs"]) == 1
    assert pr.project.cfg.primary.joinpath("hello.txt").exists() is False  # forge did not merge


def test_changes_needed_is_posted_and_the_fix_is_pushed_to_the_same_pull_request(
    pr: Harness, hub: Hub
) -> None:
    bead = pr.bead()
    pr.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": coder_steps()},
        {"match": {"role": "reviewer", "n": 1}, "steps": review_with(finding())},
        {"match": {"role": "judge"}, "steps": rule(("r1-1", "blocks"))},
        {"match": {"role": "coder", "n": 2}, "steps": coder_steps("hello, world\n")},
        {"match": {"role": "reviewer", "n": 2}, "steps": review_with()},
    )
    pr.run()
    comments = hub.pr()["comments"]
    assert comments[0].startswith("## Review by Alice: changes needed (round 1)")
    assert "### Blocking findings\n\n1. `hello.txt:1`: Greets the wrong planet." in comments[0]
    assert "   Judge: because blocks" in comments[0]
    assert comments[1].startswith("## Review by Alice: passed (round 2)")
    assert len(hub.state()["prs"]) == 1
    cfg = pr.project.cfg
    origin = Path(git(cfg.primary, "remote", "get-url", "origin"))
    branch = pr.show(bead.id).metadata["forge.branch"]
    assert git(origin, "show", f"{branch}:hello.txt") == "hello, world"


def test_forge_notices_the_merge_closes_the_bead_and_updates_main(pr: Harness, hub: Hub) -> None:
    bead = pr.bead()
    pr.engines.plan(
        {"match": {"role": "coder"}, "steps": coder_steps()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    pr.run()
    cfg = pr.project.cfg
    origin = Path(git(cfg.primary, "remote", "get-url", "origin"))
    branch = pr.show(bead.id).metadata["forge.branch"]
    # the human merges on GitHub
    git(origin, "update-ref", "refs/heads/main", git(origin, "rev-parse", branch))
    hub.set(1, state="MERGED")
    now = {"t": 2_000_000_000.0}
    d = pr.dispatcher(clock=lambda: now["t"])
    d.remote = remote.Remote(pr.project, "token-of-octo")
    d.acquire_lock()
    d.tick()
    d.shutdown()
    got = pr.show(bead.id)
    assert (got.loop, got.status) == ("done", "closed")
    assert "Pull request merged. https://github.com/octo/demo/pull/1" in got.notes
    assert (cfg.primary / "hello.txt").read_text() == "hello\n"  # main was fast-forwarded
    assert pr.project.store.bead_state(bead.id)["merged_sha"] == git(origin, "rev-parse", "main")


def test_remote_preserves_squash_merge_commit() -> None:
    pr = remote._pr({"number": 1, "state": "MERGED", "mergeCommit": {"oid": "f" * 40}})
    assert pr and pr.merged_sha == "f" * 40


def test_a_conflicting_pull_request_goes_back_for_a_rebase_and_is_force_pushed_with_lease(
    pr: Harness, hub: Hub
) -> None:
    bead = pr.bead()
    pr.engines.plan(
        {"match": {"role": "coder", "n": 1}, "steps": coder_steps()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    pr.run()
    hub.set(1, mergeable="CONFLICTING")
    now = {"t": 2_000_000_000.0}

    def tick_once() -> None:
        d = pr.dispatcher(clock=lambda: now["t"])
        d.remote = remote.Remote(pr.project, "token-of-octo")
        d.acquire_lock()
        d.tick()
        d.shutdown()

    tick_once()
    got = pr.show(bead.id)
    assert got.loop == "rebase" and "the pull request conflicts with main" in got.notes
    cfg = pr.project.cfg
    from forge import actions

    from conftest import commit_file

    commit_file(cfg.primary, "unrelated.txt", "x\n", "main moves")
    worktree = cfg.coder_worktrees()[0]
    git(worktree, "rebase", "-q", "main")
    assert actions.handoff(pr.project, bead.id, cwd=worktree).ok
    hub.set(1, mergeable="MERGEABLE")
    now["t"] += 100
    tick_once()  # rebased -> same diff -> merge, and the branch is pushed again
    tick_once()
    assert pr.show(bead.id).loop == "merge"
    origin = Path(git(cfg.primary, "remote", "get-url", "origin"))
    branch = pr.show(bead.id).metadata["forge.branch"]
    assert git(origin, "rev-parse", branch) == git(cfg.primary, "rev-parse", branch)
    assert len(hub.state()["prs"]) == 1


def test_a_closed_pull_request_parks_the_bead(pr: Harness, hub: Hub) -> None:
    bead = pr.bead()
    pr.engines.plan(
        {"match": {"role": "coder"}, "steps": coder_steps()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    pr.run()
    hub.set(1, state="CLOSED")
    d = pr.dispatcher(clock=lambda: 2_000_000_000.0)
    d.remote = remote.Remote(pr.project, "token-of-octo")
    d.acquire_lock()
    d.tick()
    d.shutdown()
    got = pr.show(bead.id)
    assert got.loop == "parked" and "closed without merging" in got.notes


def test_the_base_branch_is_never_pushed(pr: Harness) -> None:
    r = remote.Remote(pr.project, "t")
    with pytest.raises(NotAllowed, match="no agent pushes to main"):
        r.push("main")


# ---- regressions from the milestone 5-7 review ------------------------------------------------


def test_gh_output_that_is_not_json_is_tolerated() -> None:
    assert remote._json('{"number": 3, "state": "OPEN"}')["number"] == 3
    noisy = 'A new release of gh is available\n{"number": 4, "url": "u", "state": "MERGED"}\n'
    assert remote._pr(remote._json(noisy)).state == "MERGED"  # type: ignore[union-attr]
    for junk in ("", "warning: something", "{not json"):
        assert remote._pr(remote._json(junk)) is None


def test_a_misbehaving_gh_does_not_hold_up_other_beads(
    pr: Harness, hub: Hub, fake_bin: Path
) -> None:
    waiting = pr.bead("Waits on its pull request", priority=1)
    pr.engines.plan(
        {"match": {"role": "coder"}, "steps": coder_steps()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    pr.run()
    assert pr.show(waiting.id).loop == "merge"
    other = pr.bead("Other work", priority=2)
    write_script(fake_bin / "gh", "raise SystemExit('gh exploded')\n")  # every call fails
    d = pr.dispatcher(clock=lambda: 2_000_000_000.0)
    d.remote = remote.Remote(pr.project, "token-of-octo")
    assert d.run(once=True, max_sessions=1) == 0
    assert any(c["bead"] == other.id for c in pr.engines.calls())  # the other bead still ran
    assert "remote   " in pr.log()


def test_after_a_closed_pull_request_a_resumed_bead_gets_a_new_one(pr: Harness, hub: Hub) -> None:
    from forge import actions

    bead = pr.bead()
    pr.engines.plan(
        {"match": {"role": "coder"}, "steps": coder_steps()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    pr.run()
    hub.set(1, state="CLOSED")
    now = {"t": 2_000_000_000.0}

    def tick_once() -> None:
        d = pr.dispatcher(clock=lambda: now["t"])
        d.remote = remote.Remote(pr.project, "token-of-octo")
        d.acquire_lock()
        d.tick()
        d.shutdown()

    tick_once()
    assert pr.show(bead.id).loop == "parked"
    assert pr.project.store.bead_state(bead.id).get("pr") is None
    assert actions.decide(pr.project, bead.id, "accept as is; I closed it by mistake").ok
    now["t"] += 100
    tick_once()
    assert len(hub.state()["prs"]) == 2 and hub.pr(2)["state"] == "OPEN"
    assert pr.project.store.bead_state(bead.id)["pr"] == 2
