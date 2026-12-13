"""The CLI as a process: text and JSON output, session defaults, exit codes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from forge import actions, cli
from forge.api import Project

from conftest import commit_file, git


def forge(*args: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    full = {**os.environ, **(env or {})}
    return subprocess.run(
        [sys.executable, "-m", "forge", *args], cwd=cwd, env=full, capture_output=True, text=True
    )


@pytest.fixture
def bead(bd_project: Project):
    b = bd_project.tracker.create("Add a greeting", assignee="Ralph", labels=["tier:standard"])
    actions.transition(bd_project, b, "claim", "forge")
    return bd_project.tracker.show(b.id)


def test_handoff_from_a_session_uses_the_environment(bd_project, bead, worktree, repo) -> None:
    git(worktree, "checkout", "-q", "-b", f"feat/add-a-greeting-{bead.id}", "main")
    commit_file(worktree, "hello.txt", "hello\n")
    env = {
        "FORGE_PROJECT": str(repo),
        "FORGE_ROLE": "coder",
        "FORGE_BEAD": bead.id,
        "FORGE_SESSION": "s-1",
    }
    proc = forge("handoff", "--summary", "Adds a greeting.", cwd=worktree, env=env)
    assert proc.returncode == 0, proc.stderr
    assert "handed off: coding -> review" in proc.stdout
    assert bd_project.tracker.show(bead.id).loop == "review"
    changed = [e for e in bd_project.store.events() if e["type"] == "state_changed"]
    assert changed[-1]["session"] == "s-1"


def test_json_output_and_exit_code_on_refusal(bd_project, bead, repo) -> None:
    proc = forge("handoff", bead.id, "--json", cwd=repo)
    assert proc.returncode == 2
    data = json.loads(proc.stdout)
    assert data["ok"] is False and "primary checkout" in data["message"]


def test_a_session_role_cannot_use_another_roles_command(bd_project, bead, worktree, repo) -> None:
    env = {
        "FORGE_PROJECT": str(repo),
        "FORGE_ROLE": "reviewer",
        "FORGE_BEAD": bead.id,
        "FORGE_SESSION": "s-2",
    }
    proc = forge("handoff", cwd=worktree, env=env)
    assert proc.returncode == 2 and "reviewer cannot handoff" in proc.stderr
    proc = forge("park", "cannot review", cwd=worktree, env=env)
    assert proc.returncode == 2 and "cannot park a bead in state 'coding'" in proc.stderr


def test_an_agent_that_asks_has_to_offer_answers(bd_project, bead, worktree, repo) -> None:
    env = {
        "FORGE_PROJECT": str(repo),
        "FORGE_ROLE": "coder",
        "FORGE_BEAD": bead.id,
        "FORGE_SESSION": "s-3",
    }
    proc = forge("park", "Which unit?", cwd=worktree, env=env)
    assert proc.returncode == 2 and "--option" in proc.stderr and "--open" in proc.stderr
    assert bd_project.tracker.show(bead.id).loop == "coding"  # nothing was parked
    proc = forge("park", "Which unit?", "--option", "Metres", cwd=worktree, env=env)
    assert proc.returncode == 2 and "2 to 4 answers" in proc.stderr
    proc = forge(
        "park", "Which unit?", "--option", "Metres", "--option", "Feet", "--pick", "1",
        "--because", "the rest of the file is metric", cwd=worktree, env=env,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    kept = bd_project.store.bead_state(bead.id)["question"]
    assert kept["options"] == ["Metres", "Feet"] and kept["pick"] == 1 and kept["by"] == "coder"


def test_the_planning_helper_may_get_work_going_but_not_decide(bd_project, repo) -> None:
    # Found on a real run: the helper wrote a bead, the person said "assign it",
    # and forge refused the helper's `forge assign`.
    new = bd_project.tracker.create(
        "Greet",
        description="Print a greeting. Supported: ASCII names.",
        acceptance="1. It prints hello.",
        labels=["tier:trivial"],
    )
    env = {"FORGE_PROJECT": str(repo), "FORGE_ROLE": "helper", "FORGE_SESSION": "chat-1"}
    proc = forge("assign", new.id, cwd=repo, env=env)
    assert proc.returncode == 0, proc.stderr
    assert bd_project.tracker.show(new.id).assignee == "Ralph"
    for command in (["decide", new.id, "go"], ["done", new.id], ["stop"]):
        proc = forge(*command, cwd=repo, env=env)
        assert proc.returncode == 2 and "the human's command" in proc.stderr, command
    # an agent's session still cannot assign
    proc = forge("assign", new.id, cwd=repo, env={**env, "FORGE_ROLE": "coder"})
    assert proc.returncode == 2 and "the human's command" in proc.stderr


def test_park_and_status_from_the_terminal(bd_project, bead, repo) -> None:
    proc = forge("park", "needs a decision", "--bead", bead.id, cwd=repo)
    assert proc.returncode == 0, proc.stderr
    proc = forge("status", "--json", cwd=repo)
    rows = json.loads(proc.stdout)["beads"]
    assert [(r["id"], r["state"], r["waiting_on"]) for r in rows] == [(bead.id, "parked", "human")]
    text = forge("status", cwd=repo).stdout
    assert "Waiting for sam:" in text and bead.id in text
    proc = forge("decide", bead.id, "go on, use option A", cwd=repo)
    assert proc.returncode == 0 and "now coding" in proc.stdout


def test_commands_need_a_bead_outside_a_session(bd_project, repo) -> None:
    proc = forge("note", "hello", cwd=repo)
    assert proc.returncode == 2 and "Name the bead" in proc.stderr


def test_config_check_show_and_facts(bd_project, repo) -> None:
    assert "ok (demo, ship mode local, 2 coder slots)" in forge("config", cwd=repo).stdout
    shown = json.loads(forge("config", "show", "--json", cwd=repo).stdout)
    assert shown["config"]["agents"]["coder"] == "Ralph"
    assert "# Project facts" in forge("config", "facts", cwd=repo).stdout
    (repo / "forge.toml").write_text("[project]\nbead_prefix = 'tst'\n")
    proc = forge("config", cwd=repo)
    assert proc.returncode == 2 and "project.human: required" in proc.stderr


def test_bd_being_down_is_reported_not_treated_as_no_work(bd_project, repo, tmp_path) -> None:
    fail = tmp_path / "fail"
    fail.write_text("99")
    env = {"FAKE_BD_FAIL": str(fail), "FORGE_BD_BACKOFF": "0"}
    proc = forge("status", cwd=repo, env=env)
    assert proc.returncode == 1 and "bd is unavailable" in proc.stderr


def test_every_subcommand_accepts_json() -> None:
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    assert sub.choices, "no subcommands registered"
    for name, p in sub.choices.items():
        flags = {s for a in p._actions for s in a.option_strings}
        assert "--json" in flags, f"forge {name} has no --json"
        assert "--project" in flags, f"forge {name} has no --project"


def test_no_command_prints_help(capsys) -> None:
    assert cli.main([]) == 2
    assert "handoff" in capsys.readouterr().out


def test_a_session_cannot_run_the_humans_commands(bd_project, bead, worktree, repo) -> None:
    env = {
        "FORGE_PROJECT": str(repo),
        "FORGE_ROLE": "coder",
        "FORGE_BEAD": bead.id,
        "FORGE_SESSION": "s-9",
    }
    for args in (
        ["decide", bead.id, "accept as is"],
        ["done", bead.id],
        ["tier", bead.id, "trivial"],
        ["park", "x", "--as", "forge"],
    ):
        proc = forge(*args, cwd=worktree, env=env)
        assert proc.returncode == 2, args
        assert "forge session" in proc.stderr, args
    assert bd_project.tracker.show(bead.id).loop == "coding"


def test_handoff_works_through_the_bd_driver_as_the_holder(
    bd_project, bead, worktree, repo
) -> None:
    """The dispatcher's actor is "forge", the bead is held by Ralph: the guarded
    update must still be allowed to pass the bead to Alice."""
    git(worktree, "checkout", "-q", "-b", f"feat/add-a-greeting-{bead.id}", "main")
    commit_file(worktree, "hello.txt", "hello\n")
    result = actions.handoff(bd_project, bead.id, cwd=worktree)
    assert result.ok, result.message
    assert bd_project.tracker.show(bead.id).assignee == "Alice"
    actions.transition(bd_project, bead.id, "to-judge", "forge")
    actions.transition(bd_project, bead.id, "return", "forge", reason="one finding")
    assert bd_project.tracker.show(bead.id).assignee == "Ralph"


def test_a_missing_summary_file_is_an_error_not_a_traceback(bd_project, bead, repo) -> None:
    proc = forge("handoff", bead.id, "--summary-file", "/nope/missing.md", "--json", cwd=repo)
    assert proc.returncode != 0 and "Traceback" not in proc.stderr
    assert json.loads(proc.stdout)["ok"] is False


def test_precedents_can_be_seeded_shown_and_added(bd_project, repo) -> None:
    assert "No precedents yet" in forge("precedents", cwd=repo).stdout
    assert forge("precedents", "seed", cwd=repo).returncode == 0
    shown = json.loads(forge("precedents", "--json", cwd=repo).stdout)
    assert len(shown["rules"]) >= 8
    proc = forge("precedents", "add", "Hand-written fixtures are fine.", cwd=repo)
    assert proc.returncode == 0 and "- Hand-written fixtures are fine." in proc.stdout
    assert "already exists" in forge("precedents", "seed", cwd=repo).stdout
    env = {"FORGE_ROLE": "judge", "FORGE_SESSION": "s", "FORGE_PROJECT": str(repo)}
    assert (
        forge("precedents", "add", "judges cannot write rules", cwd=repo, env=env).returncode == 2
    )


def test_the_prompt_command_shows_what_a_session_would_get(bd_project, bead, repo) -> None:
    out = json.loads(forge("prompt", bead.id, "--role", "coder", "--json", cwd=repo).stdout)
    assert out["prompt"].startswith("# Session brief") and out["bytes"] < 8192


def test_project_pointing_at_a_worktree_means_the_one_project(bd_project, bead, worktree, repo):
    proc = forge("status", "--json", "--project", str(worktree), cwd=repo.parent)
    assert proc.returncode == 0, proc.stderr
    assert not (worktree / ".forge" / "state").exists()  # no second state folder
    inside = forge("status", "--json", cwd=worktree)
    assert json.loads(inside.stdout) == json.loads(proc.stdout)
    assert [row["id"] for row in json.loads(proc.stdout)["beads"]] == [bead.id]


def test_config_reports_dynamic_capacity(bd_project, repo) -> None:
    path = repo / "forge.toml"
    path.write_text(path.read_text().replace("[slots]", "[slots]\ndynamic = true"))
    assert "dynamic, up to 8 coder slots and 4 review slots" in forge("config", cwd=repo).stdout
