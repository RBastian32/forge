"""Replay three historical Forge defects. Offline unless --live is supplied."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from forge import brief, config, engines, ratelimit
from forge.api import Project
from forge.engines import SessionSpec
from forge.engines.freehand import confined_gate
from forge.env import clean_env
from forge.runner import run_session
from forge.testing import MemoryTracker

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "scripts/phase2"
MODEL = "gpt-6.3-astra"
EXPECTED = {"plan": 32, "budget": 67, "proof": 40}
CHECK = """export PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH="$PWD/src"
exec .py/bin/python3.13 -m pytest -p no:cacheprovider --tb=short tests/test_contract.py "$@"
"""


@dataclass(frozen=True)
class Task:
    base: str
    reference: str
    modules: str
    regression: str
    request: str

    @property
    def files(self):
        return [f"src/forge/{m}.py" for m in self.modules.split()]


TASKS = {
    "plan": Task(
        "413db2a",
        "7886103",
        "planfile",
        "planfile",
        "Make forge plan apply reject unknown top-level or task fields before creating or "
        "assigning anything. Name the offending keys. Preserve the existing supported "
        "schema including design. Require one complete JSON document, reporting the file, "
        "line and column on malformed JSON, even if valid JSON is embedded in prose. "
        "Preserve valid plan behavior.",
    ),
    "budget": Task(
        "7886103",
        "502e6f0",
        "actions questions",
        "spend actions",
        "Fix budget-only resumes. Granting more budget via questions.answer must preserve "
        "the tester file locks and the existing review rounds_base (including nonzero "
        "values) whether resumed in coding or review, for both human and lead answers. Keep "
        "cumulative extra spend, decision recording, routing, and ordinary non-budget "
        "decisions intact. Ordinary fix decisions still unlock files and reset the review "
        "base.",
    ),
    "proof": Task(
        "7886103",
        "502e6f0",
        "gate testsfirst repro actions",
        "testsfirst",
        "Separate actual test failures from runner errors in both testsfirst.prove and "
        "repro.run_test. Exit 0 passes. Exit 1 on custom commands means test failure. Other "
        "nonzero exits are broken and proof detail should include the exit code. For pytest "
        "and Vitest run, exit 1 requires a real failed-test summary, not a fixture, "
        "collection, or file error. Handle pytest -q and -qq, mixed errors and failures as "
        "broken, and assertion text containing counts. Use a shared rule. Strict "
        "tests-first mode must refuse an inconclusive proof. Warn mode should still report it and "
        "allow handoff.",
    ),
}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def copy_runtime(prefix, target):
    """Copy the interpreter and standard library, excluding local installed packages."""
    (target / "bin").mkdir(parents=True)
    shutil.copy2(prefix / "bin/python3.13", target / "bin/python3.13")
    lib = Path("lib/python3.13")
    shutil.copytree(
        prefix / lib, target / lib, ignore=shutil.ignore_patterns("site-packages", "__pycache__")
    )
    (target / lib / "site-packages").mkdir()


def prepare(tree, key, *, review=False):
    task = TASKS[key]
    tree.mkdir()
    data = git("archive", task.base, "src", "tests", "pyproject.toml")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(tree, filter="data")
    if hasattr(task, "contracts"):
        shown, hidden = task.contracts()
        (tree / "tests/test_contract.py").write_text(shown)
        if review:
            (tree / "tests/test_hold.py").write_text(hidden)
    else:
        shutil.copyfile(FIXTURES / f"{key}.py", tree / "tests/test_contract.py")
        if review:
            shutil.copyfile(FIXTURES / f"{key}_review.py", tree / "tests/test_hold.py")
    (tree / "check.sh").write_text(CHECK)
    # The shell can't use the developer's Python or their home directory.
    prefix = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 13) or not (prefix / "bin/python3.13").exists():
        raise RuntimeError("Run under the uv-managed CPython 3.13 on macOS")
    copy_runtime(prefix, tree / ".py")
    site = Path("lib/python3.13/site-packages")
    # Fake-engine integration tests launch python -m forge from another cwd.
    (tree / ".py" / site / "forge-trial.pth").write_text(str(tree / "src") + "\n")
    for pkg in ("pytest", "_pytest", "pygments", "packaging", "pluggy", "iniconfig", "py.py"):
        subprocess.run(
            ["cp", "-Rc", Path(sys.prefix) / site / pkg, tree / ".py" / site], check=True
        )


def snapshot(tree):
    out = {}
    for p in tree.rglob("*"):
        rel = p.relative_to(tree)
        if rel.parts[0] == ".py":
            continue
        if p.is_symlink() or not (p.is_dir() or p.is_file()):
            raise ValueError("unsafe path")
        if p.parent.name == "__pycache__" and p.suffix == ".pyc":
            continue
        if p.is_file():
            out[str(rel)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def changes(tree, before, allowed):
    after = snapshot(tree)
    edited = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    if not set(edited) <= set(allowed) or not set(edited) <= after.keys():
        raise ValueError("out-of-scope change")
    return edited


def passed(code, text, expected=None):
    last = text.strip().split("\n")[-1]
    match = re.fullmatch(r"([1-9]\d*) passed in [\d.]+s", last)
    return code == 0 and match is not None and (expected is None or int(match[1]) == expected)


def failures(tail):
    """Classify pytest's individual failure lines. The gate keeps only a tail."""
    out = {}
    for name in re.findall(r"(?m)^(?:ERROR|FAILED) tests/([^: ]+)", tail):
        kind = {
            "test_hold.py": "hidden",
            "test_contract.py": "visible",
            "test_audit.py": "audit",
        }.get(name, "regression")
        out[kind] = out.get(kind, 0) + 1
    # Only the last 60 lines are available. Don't infer the missing test suites.
    last = tail.strip().split("\n")[-1]
    count = sum(int(n) for n in re.findall(r"(\d+) (?:failed|errors?)\b", last))
    missing = count - sum(out.values())
    if missing > 0:
        out["unclassified"] = missing
    return out


def grade(key, patch, *, audit=False, control=False):
    task = TASKS[key]
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp) / "review"
        prepare(root, key, review=True)
        for name, data in patch.items():
            if name not in task.files:
                raise ValueError("unexpected path")
            (root / name).write_bytes(data)
        if audit:
            shutil.copyfile(FIXTURES / "proof_audit.py", root / "tests/test_audit.py")
            (root / "check.sh").write_text(CHECK.replace("test_contract.py", "test_audit.py"))
            return confined_gate("bash check.sh tests/test_repro.py", root, timeout=120)
        suites = " ".join(f"tests/test_{m}.py" for m in task.regression.split())
        if control:
            for name in task.calibration_exclusions():
                suites += f" --deselect=tests/test_{task.regression}.py::test_{name}"
        return confined_gate(f"bash check.sh tests/test_hold.py {suites}", root, timeout=90)


def paired(rows):
    engines = ("codex", "freehand")
    cases = sorted(
        set.intersection(
            *[
                {r["case"] for r in rows if r["engine"] == engine and r["status"] == "accepted"}
                for engine in engines
            ]
        )
    )
    return {"cases": cases, **summary([r for r in rows if r["case"] in cases])}


def summary(rows):
    totals = {}
    for engine in sorted({r["engine"] for r in rows}):
        runs = [r for r in rows if r["engine"] == engine]
        totals[engine] = dict(
            seconds=round(sum(r["seconds"] + r["gate_seconds"] for r in runs), 2),
            returns=sum(r["status"] == "returned" for r in runs),
        )
        for k in ("input", "cached", "output"):
            totals[engine][k] = None if any(r[k] is None for r in runs) else sum(r[k] for r in runs)
    return totals


def session(key, engine, tree, private, feedback):
    task = TASKS[key]
    cfg = config.from_dict(
        {
            "project": {
                "name": "forge",
                "bead_prefix": "ex",
                "human": "owner",
                "gate": "bash check.sh",
                "setup": "",
            },
            "budget": {"coder": {"max_usd": 0, "max_turns": 16}},
            "session": {"timeout": "180s"},
            "ship": {"mode": "local"},
        },
        private,
    )
    route = config.Route(engine, "claude-sonnet-5-5" if engine == "claude" else MODEL, "low")
    adapter = engines.get(engine)
    if problem := adapter.preflight(cfg, route):
        raise RuntimeError(problem)
    project = Project.for_config(cfg, tracker=MemoryTracker())
    bead = project.tracker.create(
        f"Forge {key} ({task.tier})"
        if hasattr(task, "tier")
        else "Fix " + key + " behavior in Forge",
        description=task.request,
        acceptance=(
            "1. Meet the contract above, pass the supplied regression "
            "and preserve existing behavior."
        ),
        labels=["loop:coding", "tier:" + getattr(task, "tier", "standard")],
    )
    prompt = brief.build(
        project,
        bead,
        brief.Context(
            role="coder", base="main", branch="feature", tier=getattr(task, "tier", "standard")
        ),
    )
    prompt += (
        "\n"
        + """Trial workflow replaces all version control, test-writing, and Forge CLI steps above.
Work only in this historical source snapshot. No Git, network, outside files, subagents,
or Forge commands. The regression tests have already been written. Run bash check.sh
to see them fail, fix the implementation, and rerun bash check.sh. Do not change tests
or tooling. Use grep and sed if rg is absent. Finish with a single line of the form
FORGE_HANDOFF {"summary":"what you changed and tested","files":["relative/path.py"]}
Only edit these files: """
        + ", ".join(task.files)
    )
    if feedback:
        prompt += (
            "\nThe first attempt is already applied. Failed review checks to correct:\n" + feedback
        )
    spec = SessionSpec(
        "trial",
        "coder",
        bead.id,
        prompt,
        route,
        tree,
        cfg,
        private / "session",
        16,
        1.5 if engine == "claude" else 0,
    )
    launch = adapter.launch(spec)
    if engine == "claude":
        path = Path(launch.argv[launch.argv.index("--settings") + 1])
        settings = json.loads(path.read_text())
        settings["sandbox"]["network"] = {"allowedDomains": [], "allowLocalBinding": False}
        settings["sandbox"]["filesystem"]["allowWrite"] = [str(tree)]
        settings["permissions"]["additionalDirectories"] = []
        path.write_text(json.dumps(settings))
        launch.argv += ["--no-session-persistence"]
    if engine == "codex":
        # Tighten Forge's ordinary sandbox. No extra writable roots, network or history.
        launch.argv = [
            "sandbox_workspace_write.writable_roots=[]"
            if a.startswith("sandbox_workspace_write.writable_roots=")
            else "sandbox_workspace_write.network_access=false"
            if a == "sandbox_workspace_write.network_access=true"
            else a
            for a in launch.argv
        ]
        launch.argv.insert(2, "--ephemeral")
    return run_session(
        adapter,
        launch,
        session_id="trial",
        cwd=tree,
        env=clean_env(),
        log_path=private / "run.jsonl",
        header={"engine": engine, "model": route.model},
        timeout=180,
        kill_grace=3,
    )


def evaluate(key, engine, attempt, tree, before, result):
    """Accept only a handoff matching a clean, independently graded patch."""
    t = result.totals
    row = dict(
        case=key,
        engine=engine,
        attempt=attempt,
        seconds=round(result.wall_seconds, 2),
        gate_seconds=0,
        input=(
            t.sent.get("input", 0) + t.sent.get("cache_write", 0)
            if engine in ("freehand", "claude") and t.sent
            else t.sent.get("input")
        ),
        cached=t.sent.get("cache_read"),
        output=t.output_tokens if t.sent else None,
        tools=t.tools,
        status="returned",
    )
    if hasattr(TASKS[key], "tier"):
        row.update(
            tier=TASKS[key].tier,
            kind=TASKS[key].kind,
            cost_usd=t.cost_usd if engine == "claude" else None,
            model="claude-sonnet-5-5" if engine == "claude" else MODEL,
        )
    if not (any(t.sent.values()) or t.output_tokens):
        row["input"] = row["cached"] = row["output"] = None
    if ratelimit.detect(t):
        row["status"] = "limit"
        return row, {}, ""
    if t.subtype == "error_max_budget_usd":
        row["status"] = "budget"
        return row, {}, ""
    if t.subtype == "error_max_turns":
        row["status"] = "turn_limit"
        return row, {}, ""
    if result.timed_out or result.exit_code or t.is_error or not t.finished:
        row["status"] = "timeout" if result.timed_out else "engine_error"
        return row, {}, ""
    try:
        edited = changes(tree, before, TASKS[key].files)
    except ValueError as exc:
        row["reason"] = str(exc)
        return row, {}, str(exc)
    patch = {name: (tree / name).read_bytes() for name in edited}
    line = (t.result_text or t.last_text).strip().split("\n")[-1]
    try:
        marker, body = line.split(" ", 1)
        data = json.loads(body)
        valid = (
            marker == "FORGE_HANDOFF"
            and isinstance(data, dict)
            and isinstance(data.get("summary"), str)
            and data["summary"].strip()
            and isinstance(data.get("files"), list)
            and sorted(data["files"]) == edited
        )
    except (TypeError, ValueError):
        valid = False
    if not valid or not edited:
        row["reason"] = "handoff"
        return row, patch, "Provide a nonempty FORGE_HANDOFF summary and all changed files."
    start = time.monotonic()
    gate = grade(key, patch)
    row["gate_seconds"] = round(time.monotonic() - start, 2)
    row["checks"] = gate.tail.strip().split("\n")[-1][:120]
    if not passed(gate.exit_code, gate.tail, EXPECTED[key]):
        row["failures"] = failures(gate.tail)
        return row, patch, gate.tail[-2400:]
    if key == "proof":
        secondary = grade(key, patch, audit=True)
        row["gate_seconds"] = round(time.monotonic() - start, 2)
        row["audit"] = secondary.tail.strip().split("\n")[-1][:120]
        if not passed(secondary.exit_code, secondary.tail, 17):
            row["failures"] = failures(secondary.tail)
            return row, patch, secondary.tail[-2400:]
    row["status"] = "accepted"
    return row, patch, ""


def save(out, row, patch):
    # Retain only the changed source separately from the private session logs.
    for name, body in patch.items():
        dest = out / f"{row['case']}-{row['engine']}-{row['attempt']}" / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(body)
    with (out / "results.jsonl").open("a") as handle:
        print(json.dumps(row), file=handle)
    print(json.dumps(row), flush=True)


def trial(out, key, engine):
    patch = {}
    feedback = ""
    for attempt in (1, 2):
        private = out / f"{key}-{engine}-{attempt}"
        private.mkdir()
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            tree = Path(tmp) / "tree"
            prepare(tree, key)
            before = snapshot(tree)
            for name, body in patch.items():
                (tree / name).write_bytes(body)
            result = session(key, engine, tree, private, feedback)
            row, patch, feedback = evaluate(key, engine, attempt, tree, before, result)
            save(out, row, patch)
        if row["status"] != "returned":
            break
    return row["status"]


def calibrate(key):
    task = TASKS[key]
    reference = {name: git("show", f"{task.reference}:{name}") for name in task.files}
    base, good = grade(key, {}), grade(key, reference)
    print(key, base.tail.splitlines()[-1], good.tail.splitlines()[-1], flush=True)
    if (
        base.exit_code != 1
        or "FAILED tests/test_contract.py" not in base.tail
        or not passed(good.exit_code, good.tail, EXPECTED[key])
    ):
        raise RuntimeError(f"Calibration failed: {base.tail}\n{good.tail}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Run signed-in model sessions")
    parser.add_argument("--engine", choices=["codex", "freehand"])
    parser.add_argument("--case", choices=list(TASKS))
    args = parser.parse_args()
    keys = [args.case] if args.case else list(TASKS)
    for key in keys:
        calibrate(key)
    if not args.live:
        return
    out = Path(tempfile.mkdtemp(prefix="forge-benchmark-", dir="/private/tmp"))
    print("Private results", out, flush=True)
    blocked = set()
    for i, key in enumerate(keys):
        order = ["freehand", "codex"] if i % 2 == 0 else ["codex", "freehand"]
        for engine in order:
            if engine in blocked or (args.engine and engine != args.engine):
                continue
            if trial(out, key, engine) in ("limit", "engine_error"):
                blocked.add(engine)
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    print(json.dumps({"all_attempts": summary(rows), "matched_acceptances": paired(rows)}))


if __name__ == "__main__":
    main()
