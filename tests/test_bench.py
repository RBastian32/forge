"""`forge bench`: planted defects with their own proof, and scoring against them."""

from __future__ import annotations

import random
import subprocess
import sys
from pathlib import Path

import pytest

from forge import bench, benchbuild
from forge.benchbuild import Case, Mutant
from forge.config import Config, Route

from conftest import FakeEngines, git

SOURCE = '''"""Is a value in a half-open range?"""


def in_range(value: int, low: int, high: int) -> bool:
    return low <= value and value < high
'''
TEST = """from clamp import in_range


def test_inside():
    assert in_range(5, 0, 10)


def test_edges():
    assert in_range(0, 0, 10) and not in_range(10, 0, 10)


def test_outside():
    assert not in_range(-1, 0, 10) and not in_range(11, 0, 10)
"""


def direct_pytest(root: Path, *args: str, timeout: int = 600) -> tuple[int, str]:
    """pytest without uv: the scratch repository has no project file."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=root, capture_output=True, text=True, timeout=timeout,
    )  # fmt: skip
    return proc.returncode, proc.stdout + proc.stderr


@pytest.fixture
def history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository with one ticket merged by a merge commit that names it."""
    monkeypatch.setattr(benchbuild, "pytest", direct_pytest)
    repo = tmp_path / "proj"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent))\n"
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_other.py").write_text("def test_other():\n    assert True\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    git(repo, "checkout", "-q", "-b", "feat/clamp")
    (repo / "clamp.py").write_text(SOURCE)
    (repo / "tests" / "test_clamp.py").write_text(TEST)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "clamp")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge feat/clamp: add clamp [tst-1]", "feat/clamp")
    return repo


def test_one_operator_changes_one_thing_on_a_line() -> None:
    made = dict(benchbuild.mutate_line("    if value < low and ok:  # edge"))
    assert made["lt-to-le"] == "    if value <= low and ok:  # edge"  # the comment is kept
    assert made["and-to-or"] == "    if value < low or ok:  # edge"
    assert dict(benchbuild.mutate_line("    return x + 1"))["int-plus-one"] == "    return x + 2"
    assert dict(benchbuild.mutate_line("    return a - b"))["minus-to-plus"] == "    return a + b"
    for untouched in ("import os", "    # a < b", "def f(a=1):", '    """if a < b"""', "@cache"):
        assert benchbuild.mutate_line(untouched) == []


def test_candidates_parse_and_stay_out_of_docstrings() -> None:
    source = 'def f(a):\n    """Return a\n    if a > 1.\n    """\n    return a > 1\n'
    found = benchbuild.candidates(source, [3, 5], "m.py")
    assert {m.line for m in found} == {5}  # line 3 is inside the docstring
    assert all(m.original == "    return a > 1" for m in found)


def test_a_case_is_a_defect_the_tickets_own_tests_prove(history: Path, tmp_path: Path) -> None:
    listed = benchbuild.tickets(history)
    assert [(t, title) for _, _, t, title in listed] == [("tst-1", "Merge feat/clamp: add clamp")]
    merge, base, ticket, title = listed[0]
    assert benchbuild.added_lines(history, base, merge) == {"clamp.py": list(range(1, 6))}
    assert benchbuild.changed_tests(history, base, merge) == ["tests/test_clamp.py"]
    probe = tmp_path / "probe"
    benchbuild.checkout(history, probe, "HEAD")
    case = benchbuild.find_case(probe, merge, base, ticket, title, random.Random(3), tries=20)
    assert case is not None and case.mutant.file == "clamp.py"
    assert case.hidden_tests == ["tests/test_clamp.py"] and case.failing
    assert (probe / "clamp.py").read_text() == SOURCE  # the probe is left as it was
    # the two variants: the proving tests are gone from both, and both pass what is left
    for variant in bench.VARIANTS:
        root = tmp_path / variant
        benchbuild.make_workspace(history, root, case, bug=variant == "bug")
        assert not (root / "tests" / "test_clamp.py").exists()
        assert direct_pytest(root)[0] == 0
        assert ((root / "clamp.py").read_text() == SOURCE) == (variant == "clean")
    # and the hidden test tells them apart: it is the answer key
    for variant, expected in (("bug", 1), ("clean", 0)):
        root = tmp_path / variant
        (root / "tests" / "test_clamp.py").write_text(TEST)
        assert direct_pytest(root, "tests/test_clamp.py")[0] == expected
    assert Case.from_json(case.to_json()) == case


def test_build_writes_the_cases_and_skips_tickets_with_no_fit(
    history: Path, tmp_path: Path
) -> None:
    out = tmp_path / "bench"
    said: list[str] = []
    result = bench.build(
        history, out, pairs=5, spec_of=lambda t: f"## spec of {t}", progress=said.append
    )
    assert result.ok and result.data["pairs"] == 1
    (case,) = bench.load_cases(out)
    assert case.spec == "## spec of tst-1" and "proved by" in said[0]
    assert bench.workspace(out, case, "bug").is_dir() and not (out / "probe").exists()
    empty = tmp_path / "none"
    empty.mkdir()
    git(empty, "init", "-q", "-b", "main")
    git(empty, "commit", "-q", "--allow-empty", "-m", "nothing")
    assert not bench.build(empty, tmp_path / "b2").ok


def case_with_claim(n: int) -> Case:
    return Case(
        id=f"c{n}", ticket=f"tst-{n}", title="T", merge="m", base="b",
        mutant=Mutant("clamp.py", 5, "lt-to-le", "a", "b"), hidden_tests=["tests/t.py"],
        failing=["tests/t.py::x"], spec="## T", claim={"title": "t", "problem": "p"},
    )  # fmt: skip


def test_scoring_counts_blocks_on_real_and_false_claims() -> None:
    judge = {
        "arm": "judge", "label": "j1", "cost_usd": 0.5,
        "items": {
            "c1:bug": {"ruling": "blocks"}, "c1:clean": {"ruling": "blocks"},
            "c2:bug": {"ruling": "follow_up"}, "c2:clean": {"ruling": "not_blocking"},
            "c3:bug": {"ruling": ""},
        },
    }  # fmt: skip
    row = bench.summarise(judge)
    assert (row["blocked_real"], row["real"]) == (1, 2)
    assert (row["blocked_false"], row["false"]) == (1, 2) and row["no_answer"] == 1
    verify = {
        "arm": "verify", "label": "v",
        "items": {
            "c1:bug": {"here": "fails", "other": "passes", "follows_spec": None},
            "c1:clean": {"here": "passes", "other": "fails"},
            "c2:bug": {"here": "broken", "other": "missing"},  # an import error proves nothing
            "c2:clean": {"here": "fails", "other": "fails", "follows_spec": False},
            "c3:clean": {"here": "fails", "other": "fails", "follows_spec": True},
        },
    }  # fmt: skip
    row = bench.summarise(verify)
    assert (row["blocked_real"], row["real"]) == (1, 2)
    assert (row["blocked_false"], row["false"]) == (1, 3)  # the spec check stopped c2
    assert row["sound_proofs"] == 1 and row["failing_tests_on_clean"] == 2


def test_panels_are_computed_three_ways() -> None:
    def j(label: str, **items: str) -> dict:
        rows = {k.replace("_", ":"): {"ruling": v} for k, v in items.items()}
        return {"arm": "judge", "label": label, "items": rows}

    a = j("a", c1_bug="blocks", c1_clean="blocks", c2_bug="not_blocking")
    b = j("b", c1_bug="blocks", c1_clean="not_blocking", c2_bug="blocks")
    rows = {r["label"]: r for r in bench.panels([a, b])}
    assert rows["a + b (any blocks)"]["blocked_real"] == 2
    assert rows["a + b (all block)"]["blocked_real"] == 1
    assert rows["a + b (any blocks)"]["blocked_false"] == 1
    assert rows["a + b (all block)"]["blocked_false"] == 0


def test_the_judge_arm_asks_once_per_variant_and_can_resume(
    cfg: Config, engines: FakeEngines, tmp_path: Path
) -> None:
    out = tmp_path / "bench"
    cases = [case_with_claim(1)]
    bench.save_cases(out, cases)
    for variant in bench.VARIANTS:
        root = bench.workspace(out, cases[0], variant)
        root.mkdir(parents=True)
        git(root, "init", "-q", "-b", "main")
        git(root, "commit", "-q", "--allow-empty", "-m", "x")
    ruling = {
        "rulings": [{"id": "r1-1", "ruling": "blocks", "reason": "it breaks"}],
        "question": "",
    }
    engines.plan({"steps": [{"result": {"structured": ruling}}]})
    route = Route(engine="claude", model="claude-sonnet-5-5", effort="medium")
    result = bench.judge_arm(cfg, out, route)
    assert result.ok and (result.data["blocked_real"], result.data["blocked_false"]) == (1, 1)
    assert len(engines.calls()) == 2
    prompt = engines.calls()[0]["argv"][1]
    assert "## Findings to rule on" in prompt and "# Your role: judge" in prompt
    bench.judge_arm(cfg, out, route)  # everything is answered already
    assert len(engines.calls()) == 2
    text = bench.report(out).message
    assert "cc/claude-sonnet-5-5" in text and "1 of 1" in text
