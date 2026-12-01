"""When the proof cannot be made, git's reason is shown to nobody.

`describe()` now picks git's `fatal:` line, but `actions.tests_first` uses the
text of `describe()` only in the refusal for "not-proved" / "no-tests". For
status "error" the handoff prints and notes just "Tests first: error.", the
reviewer is told "the check could not be run", and the reason stays in
state.json. So a session whose proof fails still shows no reason.
"""

from __future__ import annotations

import os
from pathlib import Path

from test_checks import first_tests_harness, with_test

from conftest import FakeEngines


def test_a_proof_that_cannot_be_made_says_why_at_the_handoff(
    repo: Path, engines: FakeEngines
) -> None:
    h = first_tests_harness(repo, engines, "warn")
    bead = h.bead()
    scratch = h.project.cfg.state_dir / "tmp"  # where the proof makes its base checkout
    scratch.mkdir(parents=True, exist_ok=True)
    os.chmod(scratch, 0o555)  # git cannot make the checkout here
    try:
        engines.plan(
            {"match": {"role": "coder"}, "steps": with_test("test -f hello.txt")},
            {"match": {"role": "reviewer"}, "steps": [{"say": "x"}]},
        )
        h.run(max_sessions=2)
    finally:
        os.chmod(scratch, 0o755)
    saved = h.project.store.bead_state(bead.id)["tests_first"]
    assert saved["status"] == "error" and "fatal:" in saved["detail"], saved  # git said why
    (run,) = [r for r in engines.runs() if r["cmd"][:2] == ["forge", "handoff"]]
    reviewer = next(c for c in engines.calls() if c["role"] == "reviewer")
    shown = "\n".join([run["out"], run["err"], h.show(bead.id).notes, reviewer["argv"][1]])
    assert "Permission denied" in shown or "fatal:" in shown, (
        f"handoff printed: {run['out']!r} {run['err']!r}"
    )
