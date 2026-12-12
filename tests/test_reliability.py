import sys
from dataclasses import replace

import pytest
from test_planfile import task, write
from test_setup_init import go, tools  # noqa: F401
from test_testsfirst import branch, prove_it

from forge import actions, brief, config, inbox, planfile, questions, ui
from forge.beads import Update
from forge.testsfirst import is_test

from conftest import commit_file


@pytest.fixture(autouse=True)
def offline_npm(fake_bin):
    npm = fake_bin / "npm"
    npm.write_text(
        "#!/bin/sh\ncase $1 in ci) test -f package-lock.json ;; "
        "test) test -f package.json ;; *) exit 1 ;; esac\n"
    )
    npm.chmod(0o755)


@pytest.mark.parametrize(
    "command",
    [
        "forge_nonexistent_runner {files}",
        f"{sys.executable} -m pytest -q {{files}}",
        "sh -c 'exit 2' {files}",
    ],
)
def test_invalid_runner_is_inconclusive(repo, tmp_path, command):
    base = branch(repo)
    commit_file(repo, "test_empty.py", "def helper(): pass\n")
    proof = prove_it(repo, base, tmp_path, command=command)
    assert proof.status == "error" and "exit" in proof.detail


def test_strict_proof_fails_closed(project):
    project.cfg = replace(project.cfg, tests=replace(project.cfg.tests, first="require"))
    b = project.tracker.create("check")
    refusal, _ = actions.tests_first(project, b, project.cfg.primary, "missing_base")
    assert refusal and not refusal.ok and "could not" in refusal.message


def test_budget_resume_preserves_constraints(project):
    p = project
    p.cfg = replace(p.cfg, spend=replace(p.cfg.spend, per_bead_usd=4))
    b = p.tracker.create("feature", assignee="Ralph", labels=["round:2"])
    actions.transition(p, b.id, "claim", "forge")
    p.store.set_bead_state(b.id, tester_files={"test_a.py": "abc"}, rounds_base=0)
    actions.transition(p, b.id, "park", "forge", reason="budget: used $4.00")
    result = questions.answer(p, b.id, 1, via="lead")
    assert result.ok, result.message
    s = p.store.bead_state(b.id)
    assert s["budget_extra"] == 4
    assert s["tester_files"] == {"test_a.py": "abc"} and s["rounds_base"] == 0


def test_look_stays_until_explicit_acknowledgement(project):
    b = project.tracker.create("UI", acceptance="1. LOOK: Does the layout read well?")
    project.tracker.update(b.id, Update(status="closed", add_labels=("loop:accept",)))
    assert ui.act(project, "seen", {"bead": b.id}).ok
    assert project.tracker.show(b.id).loop == "accept"
    assert ui.needs_you(project)[0]["kind"] == "merged"
    assert ui.bead_detail(project, b.id).data["look"]
    assert "I checked" in ui.page()
    assert ui.act(project, "done", {"bead": b.id}).ok
    assert not inbox.collect(project)


@pytest.mark.parametrize(
    "edit",
    [
        {"acceptance": ["b(2) is 8"]},
        {"depends_on": []},
        {"description": "Revised. Supported: positive integers."},
    ],
)
def test_stale_plan_is_detected_before_assignment(project, tmp_path, edit):
    path = write(tmp_path, task("a"), task("b", depends_on=["a"]))
    assert planfile.apply(project, path).ok
    path = write(tmp_path, task("a"), task("b", **({"depends_on": ["a"]} | edit)), task("c"))
    preview = planfile.apply(project, path, dry_run=True)
    assert preview.data["changed"]["b"] == list(edit)
    result = planfile.apply(project, path, assign=True)
    assert not result.ok and next(iter(edit)) in result.message
    rows = project.tracker.list()
    assert len(rows) == 2 and not any(b.assignee for b in rows)


def test_vitest_setup(tools, tmp_path):  # noqa: F811
    root = tmp_path / "web"
    root.mkdir()
    (root / "package.json").write_text('{"devDependencies":{"vitest":"4.0.0"}}')
    (root / "package-lock.json").write_text("{}")
    (root / ".gitignore").write_text("node_modules/\n")
    r = go(root, use_uv=False, github="off", gate="npm test")
    assert r.ok, r.message
    assert r.data["gate"]["passed"]
    assert next(s for s in r.data["steps"] if s["step"] == "worktrees")["status"] == "done"
    cfg = config.load(root / "forge.toml")
    assert cfg.project.setup.startswith("npm ci") and cfg.project.gate == "npm test"
    assert is_test("src/page.spec.tsx", cfg.tests.patterns)
    assert "vitest run" in cfg.tests.command and "{files}" in cfg.tests.command
    assert "vitest run" in cfg.review.repro_command and "{file}" in cfg.review.repro_command


def test_unknown_npm_runner_is_not_pytest(tools, tmp_path):  # noqa: F811
    root = tmp_path / "other"
    r = go(root, use_uv=False, github="off", gate="npm test")
    assert not r.ok and "runner" in r.message.lower() and not (root / "forge.toml").exists()


def test_minimal_prompt_is_opt_in_and_scoped(project):
    b = project.tracker.create("Double", acceptance="1. double(2) returns 4")
    project.store.set_bead_state(b.id, tester_files={"test_a.py": "abc"})

    def prompt(role):
        return brief.build(project, b, brief.Context(role=role, base="main"))

    normal = prompt("coder")
    tester = prompt("tester")
    project.cfg = replace(project.cfg, routing=replace(project.cfg.routing, minimal_coder=True))
    small = prompt("coder")
    assert len(small) < len(normal) * 0.8 and prompt("tester") == tester
    for phrase in (
        "double(2) returns 4",
        "test_a.py",
        "forge handoff",
        "forge park",
        "forge block",
        "do not push",
        "forge.toml",
        "LOOK:",
    ):
        assert phrase in small


def test_pytest_fixture_error_is_not_proof(repo, tmp_path):
    base = branch(repo)
    commit_file(repo, "test_setup.py", "def test_value(no_such_fixture): pass\n")
    proof = prove_it(repo, base, tmp_path, command=f"{sys.executable} -m pytest -q {{files}}")
    assert proof.status == "error"


def test_vitest_loader_error_is_not_proof(repo, tmp_path):
    from forge.gate import GateResult

    base = branch(repo)
    commit_file(repo, "page.test.ts", "")

    def broken(command, *args, **kw):
        return GateResult(False, 1, 0, "Failed Suites 1\nTests no tests", command)

    from forge.testsfirst import prove

    assert (
        prove(
            repo,
            base,
            patterns=["*.test.ts"],
            command="node_modules/.bin/vitest run --no-color {files}",
            timeout=30,
            scratch=tmp_path / "tmp",
            runner=broken,
        ).status
        == "error"
    )


def test_review_filename_is_discoverable_by_vitest(tmp_path):
    import tomllib

    from forge.setup.init import _npm_profile

    (tmp_path / "package.json").write_text('{"devDependencies":{"vitest":"4.0.0"}}')
    (tmp_path / "package-lock.json").write_text("{}")
    cfg = config.from_dict(
        tomllib.loads(
            _npm_profile(
                tmp_path, config.default_toml(name="web", prefix="web", human="sam", mode="local")
            )
        ),
        tmp_path,
    )
    name = cfg.review.repro_name.format(bead="demo", round=1, n=1)
    assert is_test(name, cfg.tests.patterns)


def test_existing_npm_project_can_keep_a_custom_gate(tools, tmp_path):  # noqa: F811
    root = tmp_path / "custom"
    root.mkdir()
    (root / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    result = go(root, use_uv=False, github="off", gate="npm test")
    assert result.ok and "runner" in result.message.lower()
    cfg = config.load(root / "forge.toml")
    assert cfg.tests.first == "off" and cfg.review.require_repro == "off"
    assert cfg.project.gate == "npm test"


def test_proof_rejects_fixture_error_that_prints_failed_count(repo, tmp_path):
    base = branch(repo)
    commit_file(
        repo,
        "test_log.py",
        "import pytest\n@pytest.fixture\ndef bad():\n"
        "    raise ValueError('1 failed')\ndef test_error(bad): pass\n",
    )
    proof = prove_it(repo, base, tmp_path, command=f"{sys.executable} -m pytest -q {{files}}")
    assert proof.status == "error"


def test_dirty_npm_manifest_not_in_worktree_is_caught(tools, tmp_path):  # noqa: F811
    from conftest import git

    root = tmp_path / "web"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    commit_file(root, "package.json", '{"devDependencies":{"vitest":"4.0.0"}}')
    (root / "package-lock.json").write_text("{}")
    result = go(root, use_uv=False, github="off", gate="npm test")
    assert not result.ok and "package-lock.json" in result.message
    assert not (root / "forge.toml").exists()


@pytest.mark.parametrize("flags", ["-q", "-qq"])
def test_pytest_true_failure_even_when_quiet_or_output_mentions_error(repo, tmp_path, flags):
    base = branch(repo)
    commit_file(repo, "test_failure.py", "def test_it(): assert False, '1 error'\n")
    proof = prove_it(repo, base, tmp_path, command=f"{sys.executable} -m pytest {flags} {{files}}")
    assert proof.status == "proved", proof.detail


def test_pytest_quiet_summary(repo, tmp_path):
    base = branch(repo)
    commit_file(repo, "test_failure.py", "def test_it(): assert False\n")
    proof = prove_it(repo, base, tmp_path, command=f"{sys.executable} -m pytest -qq {{files}}")
    assert proof.status == "proved", proof.detail


def test_closed_promoted_task_does_not_block_new_assignment(project, tmp_path):
    path = write(tmp_path, task("a"))
    first = planfile.apply(project, path).data["created"]["a"]
    assert actions.promote(project, project.tracker.show(first), "retry") == "hard"
    project.tracker.update(first, Update(status="closed"))
    path = write(tmp_path, task("a"), task("b"))
    result = planfile.apply(project, path, assign=True)
    assert result.ok and result.data["assigned"] == [result.data["created"]["b"]]


@pytest.mark.parametrize("installed", [False, True])
def test_npm_primary_gate_on_fresh_and_existing_install(tools, tmp_path, installed):  # noqa: F811
    root = tmp_path / "web"
    root.mkdir()
    (root / "package.json").write_text('{"devDependencies":{"vitest":"4.0.0"}}')
    (root / "package-lock.json").write_text("{}")
    if installed:
        (root / "node_modules").mkdir()
        (root / "node_modules" / "ready").touch()
    (tools / "npm").write_text("""#!/bin/sh
case $1 in
ci) mkdir node_modules && touch node_modules/ready && touch node_modules/installed ;;
test) test -f node_modules/ready ;;
*) exit 1 ;;
esac
""")
    result = go(root, use_uv=False, github="off", gate="npm test")
    assert result.ok and result.data["gate"]["passed"], result.message
    assert (root / "node_modules" / "installed").exists() != installed


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("", True),
        (
            "⎯⎯ Failed Suites 1 ⎯⎯\n FAIL test_y.ts [ test_y.ts ]\nError: Cannot find module\n",
            False,
        ),
        ("── Failed Suites 2 ──\n", False),
        ("\x1b[31m⎯ Failed Suites 1 ⎯\x1b[0m\n", False),
        ("  Errors  1 error\n", False),
        ("⎯⎯ Failed Tests 1 ⎯⎯\n", True),
    ],
)
def test_vitest_runner_errors_are_not_proof(heading, expected):
    from forge.gate import GateResult, test_failure

    output = heading + " Test Files  2 failed (2)\n      Tests  1 failed (1)"
    assert test_failure(GateResult(False, 1, 0.1, output, "vitest run check.ts")) is expected
