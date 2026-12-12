"""Controlled replay of a verified Phase 3 mistake. Never changes project memory."""

import argparse
import tempfile
from pathlib import Path

import phase3

from forge import config, lessons
from forge.findings import Finding, Review

bench = phase3.bench


def seed(private: Path, treatment: bool):
    cfg = config.from_dict(
        {"project": {"bead_prefix": "ex", "human": "owner"}, "ship": {"mode": "local"}}, private
    )
    if treatment:
        finding = Finding(
            id="r1-1",
            severity="P0",
            file="src/forge/speccheck.py",
            line=0,
            title="Mixed criteria include middle items in worded ranges such as 'through'",
            problem="An intervening testable criterion was ignored.",
            ruling="blocks",
        )
        lessons.record_review(cfg, "ex-audit", Review(bead="ex-audit", round=1, findings=[finding]))
    for i in range(20):
        lessons.add(cfg, f"Layout example {i}: preserve panel spacing.")
    return cfg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    print(phase3.calibrate("mixed"), flush=True)
    if not args.live:
        return
    out = Path(tempfile.mkdtemp(prefix="forge-phase4-", dir="/private/tmp"))
    print("Private results", out, flush=True)
    stopped = set()
    for engine, treatment in [
        ("claude", False),
        ("codex", True),
        ("codex", False),
        ("claude", True),
    ]:
        if engine in stopped:
            continue
        private = out / f"{engine}-{treatment}"
        private.mkdir()
        seed(private, treatment)
        with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
            tree = Path(tmp) / "tree"
            bench.prepare(tree, "mixed")
            before = bench.snapshot(tree)
            result = bench.session("mixed", engine, tree, private, "")
            row, patch, _ = bench.evaluate("mixed", engine, 1, tree, before, result)
            row["memory"] = treatment
            bench.save(private, row, patch)
            if row["status"] in ("limit", "engine_error", "timeout"):
                stopped.add(engine)


if __name__ == "__main__":
    main()
