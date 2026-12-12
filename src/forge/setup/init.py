"""``forge init``: set a project up for forge (replaces bootstrap.sh and worktrees.sh).

All checks run before anything is changed. Then each step skips itself when
its work is already done, so running init twice is safe, and every step is
reported in ``Result.data["steps"]``. No token is read or printed here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge import config as config_mod
from forge import gate, gitops, precedents, registry
from forge.api import Result
from forge.config import ConfigError
from forge.setup import interactive, update

Run = Callable[..., Any]
EXTRA_IGNORE = (".venv/", "__pycache__/")
RUFF_CONFIG = '\n[tool.ruff.lint]\nselect = ["E", "F", "I"]\n'
# A bare uv project installs no package, so tests could not import a module at
# the project root; the first real coder session had to add this itself.
PYTEST_CONFIG = '\n[tool.pytest.ini_options]\npythonpath = ["."]\n'
SMOKE_TEST = (
    '"""A first test, so that the gate has something to run."""\n\n\n'
    "def test_smoke() -> None:\n    assert True\n"
)


def _q(text: str) -> str:
    """``text`` as the inside of a TOML basic string."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def render_toml(
    *,
    name: str,
    prefix: str,
    human: str,
    mode: str,
    github_account: str,
    gate_command: str | None,
    coder: str,
    reviewer: str,
    slots: int,
    use_uv: bool = True,
) -> str:
    kwargs: dict[str, Any] = {
        "name": _q(name),
        "prefix": _q(prefix),
        "human": _q(human),
        "mode": _q(mode),
        "github_account": _q(github_account),
    }
    if gate_command is not None:
        kwargs["gate"] = _q(gate_command)
    text = config_mod.default_toml(**kwargs)
    text = text.replace(
        '[agents]\ncoder = "Ralph"\nreviewer = "Alice"',
        f'[agents]\ncoder = "{_q(coder)}"\nreviewer = "{_q(reviewer)}"',
    )
    if not use_uv:
        # Not a uv project: the default set-up of a work folder (`uv sync`) and
        # the commands that run tests with pytest do not apply. The project
        # says its own ([tests] command, [review] repro_command).
        text = text.replace(
            'facts = """',
            '# What to run in a fresh work folder ("": nothing).\nsetup = ""\nfacts = """',
            1,
        )
    return text.replace("[slots]\ncoder = 2", f"[slots]\ncoder = {int(slots)}")


def _problems(
    directory: Path,
    text: str,
    *,
    mode: str,
    force: bool,
    use_bd: bool,
    use_uv: bool,
) -> list[str]:
    problems: list[str] = []
    if mode not in ("pr", "local"):
        problems.append(f"mode must be pr or local (got {mode!r})")
    try:
        config_mod.from_dict(tomllib.loads(text), directory)
    except tomllib.TOMLDecodeError as exc:
        problems.append(f"the settings cannot be written as TOML: {exc}")
    except ConfigError as exc:
        problems.extend(exc.errors)
    tools = ["git"]
    if use_uv:
        tools.append("uv")
    if use_bd:
        tools.append("bd")
    if mode == "pr":
        tools.append("gh")
    problems.extend(
        f"{tool} is not installed or not on PATH" for tool in tools if not shutil.which(tool)
    )
    if (directory / config_mod.CONFIG_NAME).exists() and not force:
        problems.append(
            f"{directory / config_mod.CONFIG_NAME} already exists (use --force to run the "
            "remaining steps; the file is kept)"
        )
    for doc in update.DOC_FILES:
        path = directory / doc
        if path.exists():
            text = path.read_text(errors="replace")
            has_block = "FORGE INTERACTIVE" in text
            if has_block and not interactive.markers_intact(text):
                problems.append(
                    f"{path} has a damaged forge section (its BEGIN/END FORGE INTERACTIVE "
                    "markers do not pair up); repair or remove the markers first"
                )
    if (directory / ".git").exists():
        branch = gitops.git(directory, "symbolic-ref", "--short", "HEAD", check=False)
        has_commit = gitops.ok(directory, "rev-parse", "--verify", "--quiet", "HEAD")
        if has_commit and branch.stdout.strip() != "main":
            problems.append(f"the checkout is on '{branch.stdout.strip()}'; forge needs it on main")
    return problems


class _Steps:
    def __init__(self) -> None:
        self.items: list[dict[str, str]] = []

    def add(self, step: str, status: str, detail: str = "") -> None:
        self.items.append({"step": step, "status": status, "detail": detail})


def _changed_paths(directory: Path) -> set[str]:
    """Paths that differ from the last commit, untracked files included."""
    out = gitops.git(
        directory, "status", "--porcelain", "--untracked-files=all", "-z", check=False
    ).stdout
    paths: set[str] = set()
    entries = out.split("\0")
    skip = False
    for entry in entries:
        if skip or len(entry) < 4:
            skip = False
            continue
        paths.add(entry[3:])
        skip = entry[0] in "RC"  # a rename is followed by its old name
    return paths


def _sh(run: Run, argv: list[str], cwd: Path) -> tuple[bool, str]:
    try:
        proc = run(argv, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except OSError as exc:
        return False, str(exc)
    tail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
    return proc.returncode == 0, tail


NPM_SETUP = "npm ci --ignore-scripts --no-audit --no-fund"


def _npm_profile(directory: Path, text: str) -> str:
    """Configure the same runner for the gate, base checks and review tests."""
    try:
        package = json.loads((directory / "package.json").read_text())
    except (OSError, ValueError):
        package = None
    if not isinstance(package, dict):
        raise ValueError("Cannot determine the npm runner. A valid package.json is required.")
    if not any(
        isinstance(package.get(k), dict) and "vitest" in package[k]
        for k in ("dependencies", "devDependencies")
    ):
        # Do not run Python proof commands against an unrelated npm project.
        return (
            text
            + """
# Configure single-file test commands for your runner before enabling proof checks.
[tests]
first = "off"
tester = []
patterns = []
command = ""

[review]
require_repro = "off"
repro_command = ""
"""
        )
    if not (directory / "package-lock.json").is_file():
        raise ValueError("Vitest needs package-lock.json for reproducible npm ci in each checkout.")
    if (directory / ".git").exists():
        for name in ("package.json", "package-lock.json"):
            if not gitops.ok(directory, "cat-file", "-e", f"HEAD:{name}") or not gitops.ok(
                directory, "diff", "--quiet", "HEAD", "--", name
            ):
                raise ValueError(f"Commit {name} first so npm ci can use it in every checkout.")
    patterns = [
        f"*.{kind}.{ext}"
        for kind in ("test", "spec")
        for ext in ("js", "jsx", "ts", "tsx", "mjs", "mts", "cjs", "cts")
    ]
    text = text.replace('setup = ""', f'setup = "{NPM_SETUP}"', 1)
    runner = "node_modules/.bin/vitest run --no-color"
    return (
        text
        + f"""
[tests]
patterns = {json.dumps(patterns)}
command = "{runner} {{files}}"

[review]
repro_command = "{runner} {{file}}"
repro_name = "review_{{bead}}_r{{round}}_{{n}}.test.js"
"""
    )


def init(
    directory: Path | str,
    *,
    name: str,
    prefix: str,
    human: str,
    mode: str = "pr",
    github_account: str = "",
    gate: str | None = None,
    coder: str = "Ralph",
    reviewer: str = "Alice",
    slots: int = 2,
    force: bool = False,
    use_bd: bool = True,
    use_uv: bool = True,
    github: str = "private",
    local_only: bool = False,
    run: Run = subprocess.run,
) -> Result:
    directory = Path(directory).resolve()
    text = render_toml(
        name=name or directory.name,
        prefix=prefix,
        human=human,
        mode=mode,
        github_account=github_account,
        gate_command=gate,
        coder=coder,
        reviewer=reviewer,
        slots=slots,
        use_uv=use_uv,
    )
    if not use_uv and (gate or "").startswith("python3 "):
        text += """
[tests]
command = "python3 -m unittest {files}"

[review]
repro_command = "python3 -m unittest {file}"
"""
    if local_only:
        text = text.replace("[ship]\n", '[ship]\npush = false\ngithub = "off"\n', 1)
    if (
        not use_uv
        and (gate or "").strip().startswith("npm ")
        and not (directory / config_mod.CONFIG_NAME).exists()
    ):
        try:
            text = _npm_profile(directory, text)
        except ValueError as exc:
            return Result.fail(f"forge init changed nothing. {exc}", 2)
    problems = _problems(directory, text, mode=mode, force=force, use_bd=use_bd, use_uv=use_uv)
    if problems:
        return Result.fail(
            "forge init changed nothing. Fix these first:\n- " + "\n- ".join(problems),
            2,
            problems=problems,
        )
    steps = _Steps()
    if 'require_repro = "off"' in text:
        steps.add(
            "test runner",
            "warning",
            "Unknown npm runner. The gate remains active. Tester, tests-first and review "
            "proofs are off until you configure [tests] and [review] in forge.toml.",
        )

    result = _apply(
        directory, text, steps,
        mode=mode, use_bd=use_bd, use_uv=use_uv, run=run,
        github=github, name=name or directory.name,
    )  # fmt: skip
    return result


def _finish(steps: _Steps, ok: bool, extra: dict[str, Any]) -> Result:
    lines = [
        f"{s['status']:8} {s['step']}" + (f": {s['detail']}" if s["detail"] else "")
        for s in steps.items
    ]
    data = {"steps": steps.items, **extra}
    if ok:
        return Result(True, "\n".join(lines), data=data)
    return Result.fail("forge init stopped:\n" + "\n".join(lines), 1, **data)


def _apply(
    directory: Path,
    text: str,
    steps: _Steps,
    *,
    mode: str,
    use_bd: bool,
    use_uv: bool,
    run: Run,
    github: str = "off",
    name: str = "",
) -> Result:
    directory.mkdir(parents=True, exist_ok=True)
    extra: dict[str, Any] = {"directory": str(directory)}

    def stop(step: str, detail: str) -> Result:
        steps.add(step, "failed", detail)
        return _finish(steps, False, extra)

    # What was already uncommitted before init started is the person's own
    # work and stays out of init's commit.
    before = _changed_paths(directory) if (directory / ".git").exists() else set()

    # git
    if (directory / ".git").exists():
        steps.add("git", "skipped", "already a repository")
    else:
        good, tail = _sh(run, ["git", "init", "-b", "main"], directory)
        if not good:
            return stop("git", tail)
        steps.add("git", "done", "git init -b main")

    # uv, ruff, pytest
    if use_uv:
        py = directory / "pyproject.toml"
        new_project = not py.exists()
        if py.exists():
            steps.add("uv", "skipped", "pyproject.toml exists")
        else:
            good, tail = _sh(run, ["uv", "init", "--bare"], directory)
            if not good:
                return stop("uv", tail)
            steps.add("uv", "done", "uv init --bare")
        body = py.read_text() if py.exists() else ""
        if "ruff" in body and "pytest" in body:
            steps.add("dev tools", "skipped", "ruff and pytest are in pyproject.toml")
        else:
            good, tail = _sh(run, ["uv", "add", "--dev", "ruff", "pytest"], directory)
            if not good:
                return stop("dev tools", tail)
            steps.add("dev tools", "done", "uv add --dev ruff pytest")
        body = py.read_text() if py.exists() else ""
        if py.exists() and "[tool.ruff" not in body:
            py.write_text(body.rstrip("\n") + "\n" + RUFF_CONFIG)
            steps.add("ruff config", "done", "lint rules E, F, I")
        else:
            steps.add("ruff config", "skipped")
        body = py.read_text() if py.exists() else ""
        if new_project and py.exists() and "[tool.pytest" not in body:
            py.write_text(body.rstrip("\n") + "\n" + PYTEST_CONFIG)
            steps.add("pytest config", "done", "tests can import modules at the project root")
        tests = directory / "tests"
        if any(tests.glob("test_*.py")) or any(tests.glob("*_test.py")):
            steps.add("smoke test", "skipped", "the project has tests")
        else:
            tests.mkdir(exist_ok=True)
            (tests / "test_smoke.py").write_text(SMOKE_TEST)
            steps.add("smoke test", "done", "tests/test_smoke.py")
    else:
        steps.add("uv", "skipped", "--no-uv")

    # bd
    if not use_bd:
        steps.add("bd", "skipped", "--no-bd")
    elif (directory / ".beads").exists():
        steps.add("bd", "skipped", ".beads exists")
    else:
        prefix = tomllib.loads(text)["project"]["bead_prefix"]
        good, tail = _sh(run, ["bd", "init", "--prefix", prefix], directory)
        if not good:
            return stop("bd", tail)
        notes = []
        for tool in ("claude", "codex"):
            if shutil.which(tool):
                ok, _ = _sh(run, ["bd", "setup", tool], directory)
                notes.append(f"setup {tool}: {'ok' if ok else 'failed (ignored)'}")
        steps.add("bd", "done", "; ".join([f"bd init --prefix {prefix}", *notes]))

    # forge.toml
    toml_path = directory / config_mod.CONFIG_NAME
    if toml_path.exists():
        steps.add("forge.toml", "skipped", "kept as it is")
    else:
        toml_path.write_text(text)
        steps.add("forge.toml", "done")
    try:
        cfg = config_mod.load(toml_path)
    except ConfigError as exc:
        return stop("forge.toml", f"does not load:\n{exc}")

    # .gitignore, precedents, interactive sections
    added = update.fix_gitignore(cfg)
    gi = directory / ".gitignore"
    have = {line.strip() for line in gi.read_text().splitlines()}
    ignores = EXTRA_IGNORE + (("node_modules/",) if (directory / "package.json").exists() else ())
    extra_lines = [line for line in ignores if line not in have]
    if extra_lines:
        body = gi.read_text()
        gi.write_text(
            body + ("" if body.endswith("\n") else "\n") + "".join(f"{x}\n" for x in extra_lines)
        )
    done = [*added, *extra_lines]
    steps.add(".gitignore", "done" if done else "skipped", ", ".join(done))
    if cfg.precedents_path.exists():
        steps.add("precedents", "skipped")
    else:
        precedents.ensure(cfg)
        steps.add("precedents", "done", ".forge/precedents.md")
    for doc in update.DOC_FILES:
        try:
            outcome = interactive.install(directory / doc, cfg)
        except ValueError as exc:
            return stop(doc, str(exc))
        steps.add(doc, "skipped" if outcome == "unchanged" else "done", outcome)
    stamped = update.write_stamp(cfg)
    steps.add("version stamp", "done" if stamped else "skipped")

    # Commit what init wrote (bd may have made a commit of its own already,
    # so "does the repository have commits" is not the question). The
    # worktrees are created from this commit and need the project files.
    first = not gitops.ok(directory, "rev-parse", "--verify", "--quiet", "HEAD")
    mine = sorted(_changed_paths(directory) - before)
    if not mine:
        steps.add("commit", "skipped", "nothing new to commit")
    else:
        good, tail = _sh(run, ["git", "add", "--", *mine], directory)
        if good:
            good, tail = _sh(run, ["git", "commit", "-m", "Set up forge", "--", *mine], directory)
        if not good:
            return stop("commit", tail)
        steps.add("commit", "done", f"{len(mine)} file(s): Set up forge")
    has_origin = gitops.ok(directory, "remote", "get-url", "origin")
    made = False
    if not has_origin and github in ("private", "public"):
        # Every project forge works on gets its own repository, so that the
        # work is on GitHub as it is built.
        from forge import github as github_mod

        status, detail = github_mod.ensure_repo(
            directory, name or directory.name, visibility=github, run=run
        )
        steps.add(
            "github",
            {"created": "done", "failed": "failed"}.get(status, "skipped"),
            detail + ("" if status != "skipped" else "; create it later with `forge github`"),
        )
        made = status == "created"
        has_origin = has_origin or made
    if made:
        steps.add("push", "done", "with the new repository")
    elif mode == "pr" and has_origin and first:
        good, tail = _sh(run, ["git", "push", "-u", "origin", "main"], directory)
        steps.add("push", "done" if good else "failed", "" if good else tail)
    else:
        why = "local mode" if mode != "pr" else "no origin remote" if not has_origin else "not new"
        steps.add("push", "skipped", why)

    # worktrees
    try:
        created = update.create_worktrees(cfg, run)
    except gitops.GitError as exc:
        return stop("worktrees", str(exc))
    if created:
        problems = [issue for _, issue in created if issue]
        steps.add(
            "worktrees",
            "failed" if problems else "done",
            f"created {len(created)}" + ("; " + "; ".join(problems) if problems else ""),
        )
    else:
        steps.add("worktrees", "skipped", "all exist")

    # A fresh clone has no dependencies in the primary checkout. npm ci removes
    # existing modules, so never run it over a developer's installation.
    modules = cfg.primary / "node_modules"
    if cfg.project.setup == NPM_SETUP and not modules.exists() and not modules.is_symlink():
        setup = gate.run_gate(
            NPM_SETUP, cfg.primary, timeout=config_mod.parse_duration(cfg.project.gate_timeout)
        )
        if not setup.passed:
            return stop("npm", setup.tail[-300:] or setup.summary())
        steps.add("npm", "done", "installed dependencies in primary checkout")

    # the gate, once
    result = gate.run_gate(
        cfg.project.gate, cfg.primary, timeout=config_mod.parse_duration(cfg.project.gate_timeout)
    )
    extra["gate"] = {"passed": result.passed, "summary": result.summary(), "tail": result.tail}
    steps.add("gate", "info", result.summary())
    registry.add(cfg.primary, cfg.project.name)  # the app lists it from now on
    return _finish(steps, True, extra)
