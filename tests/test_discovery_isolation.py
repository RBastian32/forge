"""The cell's proof, held to what the second diff review asked (item 14).

A refusal only counts when the same harmless attempt works outside the
restrictive rules; nothing runs, by any path, without a proof made for the very
rules it runs under; and the record says what the rules still let through.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from forge.discovery import cell

needs_cell = pytest.mark.skipif(
    sys.platform != "darwin" or not os.access(cell.SANDBOX, os.X_OK),
    reason="the cell is only built on macOS with sandbox-exec",
)
WALLS = (*cell.REFUSED, "memory")


def open_launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sandbox-exec that confines nothing: it drops the rules and runs."""
    fake = tmp_path / "sandbox-exec"
    fake.write_text('#!/bin/sh\nshift 2\nexec "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setattr(cell, "SANDBOX", str(fake))


# ---- a refusal is only proven against a baseline ------------------------------------------


@needs_cell
def test_every_refusal_is_recorded_with_a_baseline_that_worked_outside_the_rules():
    proof = cell.verify()
    for name in WALLS:
        assert proof["refused"][name], name
        assert proof["baseline"][name], name


@needs_cell
def test_a_denial_that_also_happens_outside_the_rules_proves_nothing(monkeypatch):
    """Something else (file permissions, an outer sandbox) refuses: not our walls."""
    real = cell.execute
    denied = {name: cell.DENIED for name in cell.REFUSED} | {n: "done" for n in cell.ALLOWED}

    def elsewhere(program: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if kwargs.get("_as") is cell._BASELINE and program == cell.CANARY:
            return {"status": "done", "output": json.dumps(denied), "detail": "", "seconds": 0}
        return real(program, *args, **kwargs)

    monkeypatch.setattr(cell, "execute", elsewhere)
    with pytest.raises(cell.Unenforced, match="outside the rules"):
        cell.verify()


@needs_cell
def test_a_memory_stop_that_happens_without_the_ceiling_proves_nothing(monkeypatch):
    real = cell.execute

    def always(program: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if program == cell.HOG:
            return {
                "status": "failed",
                "output": "",
                "detail": "",
                "seconds": 0,
                "stopped": "memory",
            }
        return real(program, *args, **kwargs)

    monkeypatch.setattr(cell, "execute", always)
    with pytest.raises(cell.Unenforced, match="memory"):
        cell.verify()


@needs_cell
def test_only_the_harmless_probes_may_run_outside_the_rules():
    with pytest.raises(cell.Unenforced, match="harmless"):
        cell.execute("print(1)", {}, "", 5.0, _as=cell._BASELINE)


# ---- nothing runs without a proof, by any path --------------------------------------------


@needs_cell
def test_run_refuses_by_itself_when_nobody_verified(tmp_path, monkeypatch):
    open_launcher(tmp_path, monkeypatch)
    with pytest.raises(cell.Unenforced, match="was not refused"):
        cell.run({}, {}, 5.0)


@needs_cell
def test_execute_refuses_by_itself_when_nobody_verified(tmp_path, monkeypatch):
    open_launcher(tmp_path, monkeypatch)
    marker = tmp_path / "ran"
    with pytest.raises(cell.Unenforced):
        cell.execute(f"open({str(marker)!r}, 'w').write('x')", {}, "", 5.0)
    assert not marker.exists()


@needs_cell
def test_a_proof_nobody_made_is_not_accepted(tmp_path, monkeypatch):
    open_launcher(tmp_path, monkeypatch)
    fake = {"method": "a test", "refused": {"network": True}, "allowed": {"library": True}}
    monkeypatch.setattr(cell, "verify", lambda: fake)
    assert cell.verify() == fake
    with pytest.raises(cell.Unenforced):
        cell.run({}, {}, 5.0)


@needs_cell
def test_a_proof_is_good_for_one_run_and_the_next_run_makes_its_own(monkeypatch):
    real = cell._prove
    made: list[int] = []

    def counted() -> dict[str, Any]:
        made.append(1)
        return real()

    monkeypatch.setattr(cell, "_prove", counted)
    cell.verify()
    assert cell.execute("print(1)", {}, "", 5.0)["output"] == "1\n"
    assert len(made) == 1
    assert cell.execute("print(2)", {}, "", 5.0)["output"] == "2\n"
    assert len(made) == 2


@needs_cell
def test_an_old_proof_is_not_used(monkeypatch):
    real = cell._prove
    made: list[int] = []

    def counted() -> dict[str, Any]:
        made.append(1)
        return real()

    monkeypatch.setattr(cell, "_prove", counted)
    cell.verify()
    monkeypatch.setattr(cell, "PROOF_SECONDS", -1.0)
    with pytest.raises(cell.Unenforced, match="proof"):
        cell.execute("print(1)", {}, "", 5.0)
    assert len(made) == 2


@needs_cell
def test_a_proof_does_not_cover_other_rules(tmp_path, monkeypatch):
    """Verified under one profile, asked to run under another: proven again, and refused."""
    cell.verify()
    monkeypatch.setattr(cell, "profile", lambda root: "(version 1)\n(allow default)")
    marker = tmp_path / "ran"
    with pytest.raises(cell.Unenforced, match="was not refused"):
        cell.execute(f"open({str(marker)!r}, 'w').write('x')", {}, "", 5.0)
    assert not marker.exists()


def test_without_the_sandbox_nothing_starts_on_any_path(tmp_path, monkeypatch):
    monkeypatch.setattr(cell, "SANDBOX", str(tmp_path / "no-such-sandbox"))
    monkeypatch.setattr(
        cell.subprocess, "Popen", lambda *a, **k: pytest.fail("started without confinement")
    )
    for attempt in (
        lambda: cell.run({}, {}, 5.0),
        lambda: cell.execute("print(1)", {}, "", 5.0),
        lambda: cell.execute(cell.CANARY, {}, "{}", 5.0, _as=cell._BASELINE),
        cell.verify,
    ):
        with pytest.raises(cell.Unenforced):
            attempt()


# ---- the record says what the rules really allow ------------------------------------------


def test_the_rules_do_not_open_metadata_or_system_settings_everywhere(tmp_path):
    rules = cell.profile(tmp_path)
    assert "(allow file-read-metadata)" not in rules
    assert "(allow sysctl-read)" not in rules
    assert "(deny default)" in rules


@needs_cell
def test_the_proof_names_what_can_still_be_read_and_that_metadata_outside_is_closed():
    proof = cell.verify()
    assert proof["exposed"] == {"metadata_outside": False}
    _, library = cell._runtime()
    assert str(library) in proof["readable"]
    assert all(place in proof["readable"] for place in cell.SYSTEM)


@needs_cell
def test_rules_that_let_metadata_through_are_recorded_as_letting_it_through(monkeypatch):
    real = cell.profile
    monkeypatch.setattr(cell, "profile", lambda root: real(root) + "\n(allow file-read-metadata)")
    proof = cell.verify()
    assert proof["exposed"] == {"metadata_outside": True}
    assert any("metadata" in line for line in proof["not_guaranteed"])
