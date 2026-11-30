"""``.forge/rulings.jsonl``: every finding the human ruled on, in their words.

The precedents file holds a few general rules. This file holds the cases: the
finding as the reviewer wrote it, whether the human said to fix it or accepted
it, and what the human said. Before the judge rules, forge looks up the past
findings most like the ones in front of it and shows them, ruling and all.
Measured elsewhere, a judge agrees with one person far better from that
person's own earlier rulings than from rules written about them.

The file is in ``.forge/`` (committed with the project), not in the state
folder: a session cannot write it. Rows are added by ``forge decide``, by the
answers to held findings, by ``forge findings mark`` and by
``forge precedents import``.
"""

from __future__ import annotations

import argparse
import math
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from forge.api import Result
from forge.config import Config
from forge.records import append_jsonl, read_jsonl

FIX, ACCEPT = "fix", "accept"
MAX_TEXT = 1200  # of a finding, as stored
_WORD = re.compile(r"[a-z_][a-z0-9_]{2,}")
# Words that say nothing about what a finding is about.
_STOP = frozenset(
    [
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "not",
        "but",
        "are",
        "was",
        "were",
        "has",
        "have",
        "had",
        "its",
        "into",
        "when",
        "then",
        "than",
        "does",
        "did",
        "can",
        "could",
        "would",
        "should",
        "may",
        "might",
        "will",
        "while",
        "where",
        "which",
        "also",
        "only",
        "still",
    ]
)


@dataclass(frozen=True)
class Ruling:
    bead: str
    finding: str  # the finding's id in its review, e.g. r1-2
    text: str  # the finding as the reviewer wrote it
    ruling: str  # "fix" or "accept"
    words: str = ""  # what the human said
    file: str = ""
    source: str = ""  # decide, hold, mark or import
    ts: float = 0.0


def path(cfg: Config) -> Path:
    return cfg.forge_dir / "rulings.jsonl"


def load(cfg: Config) -> list[Ruling]:
    rows = []
    for row in read_jsonl(path(cfg)):
        if row.get("ruling") in (FIX, ACCEPT) and row.get("text"):
            known = {k: row[k] for k in Ruling.__dataclass_fields__ if k in row}
            rows.append(Ruling(**known))
    return rows


def add(
    cfg: Config,
    *,
    bead: str,
    finding: str,
    text: str,
    ruling: str,
    words: str = "",
    file: str = "",
    source: str = "",
) -> Ruling | None:
    """Record one ruling. The same finding ruled the same way twice is kept once."""
    if ruling not in (FIX, ACCEPT):
        raise ValueError(f"a ruling is {FIX!r} or {ACCEPT!r}, not {ruling!r}")
    flat = " ".join(text.split())[:MAX_TEXT]
    if not flat:
        return None
    for old in load(cfg):
        if (old.bead, old.finding, old.ruling) == (bead, finding, ruling) and old.text == flat:
            return None
    row = Ruling(
        bead=bead,
        finding=finding,
        text=flat,
        ruling=ruling,
        words=" ".join(words.split())[:400],
        file=file,
        source=source,
        ts=round(time.time(), 1),
    )
    append_jsonl(path(cfg), asdict(row))
    return row


# ---- the nearest past rulings ------------------------------------------------


def tokens(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP]


def nearest(
    rows: list[Ruling], query: str, *, k: int = 6, exclude_bead: str = ""
) -> list[tuple[float, Ruling]]:
    """The ``k`` past rulings most like ``query``, best first (BM25 over the
    finding text and its file path). ``exclude_bead`` leaves a bead's own
    rulings out, for an evaluation that must not see the answer."""
    pool = [r for r in rows if not exclude_bead or r.bead != exclude_bead]
    docs = [tokens(f"{r.text} {r.file}") for r in pool]
    if not pool:
        return []
    count = len(docs)
    average = sum(len(d) for d in docs) / count or 1.0
    seen_in: Counter[str] = Counter()
    for doc in docs:
        seen_in.update(set(doc))
    wanted = set(tokens(query))
    scored: list[tuple[float, Ruling]] = []
    for ruling, doc in zip(pool, docs, strict=True):
        counts = Counter(doc)
        score = 0.0
        for word in wanted:
            tf = counts.get(word, 0)
            if not tf:
                continue
            idf = math.log(1 + (count - seen_in[word] + 0.5) / (seen_in[word] + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(doc) / average))
        if score > 0:
            scored.append((score, ruling))
    scored.sort(key=lambda pair: (-pair[0], -pair[1].ts))
    return scored[:k]


def render(cfg: Config, queries: list[str], *, k: int = 6, exclude_bead: str = "") -> str:
    """A section for the judge: the past findings most like these, with what
    the human ruled. Empty when there is nothing to show."""
    return render_rows(load(cfg), queries, human=cfg.project.human, k=k, exclude_bead=exclude_bead)


def render_rows(
    rows: list[Ruling], queries: list[str], *, human: str, k: int = 6, exclude_bead: str = ""
) -> str:
    best: dict[tuple[str, str, str], tuple[float, Ruling]] = {}
    for query in queries:
        for score, ruling in nearest(rows, query, k=k, exclude_bead=exclude_bead):
            key = (ruling.bead, ruling.finding, ruling.text)
            if key not in best or score > best[key][0]:
                best[key] = (score, ruling)
    chosen = sorted(best.values(), key=lambda pair: -pair[0])[:k]
    if not chosen:
        return ""
    lines = [
        f"## How {human} ruled on the most similar past findings",
        "",
        f"These are {human}'s own rulings, most similar first. Rule the way {human} would: a "
        "finding like one that was sent back to be fixed blocks; a finding like one that was "
        "accepted does not.",
        "",
    ]
    for _, r in chosen:
        verdict = "FIX IT" if r.ruling == FIX else "ACCEPTED AS IT IS"
        said = f' {human} said: "{r.words}"' if r.words else ""
        lines.append(f"- **{verdict}** ({r.bead}): {r.text[:500]}{said}")
    return "\n".join(lines)


# ---- the command ---------------------------------------------------------------


def import_evidence(cfg: Config, data_dir: Path | None = None) -> Result:
    """Load the labelled findings shipped with forge (the sandbox project's)."""
    from forge import evaljudge

    try:
        cases = evaljudge.load_cases(data_dir)
    except (OSError, ValueError, LookupError) as exc:
        return Result.fail(f"Cannot load the labelled findings: {exc}", 2)
    added = 0
    for case in cases:
        for finding in case.findings:
            row = add(
                cfg,
                bead=case.bead,
                finding=finding.id,
                text=finding.problem,
                ruling=FIX if case.expected[finding.id] == "blocks" else ACCEPT,
                words=case.decisions.get(finding.id, ""),
                file=finding.file,
                source="import",
            )
            added += row is not None
    total = len(load(cfg))
    return Result(
        True,
        f"Added {added} past rulings; {path(cfg)} now holds {total}.",
        data={"added": added, "total": total, "path": str(path(cfg))},
    )


def handle(args: argparse.Namespace, cfg: Config) -> Result:
    """``forge precedents cases | nearest "<text>" | import``."""
    from forge import cli

    if args.action == "import":
        cli._human_only(args, "precedents import")
        return import_evidence(cfg, Path(args.data) if args.data else None)
    rows = load(cfg)
    if args.action == "nearest":
        if not args.rule:
            return Result.fail('Usage: forge precedents nearest "<the finding>"', 2)
        found = nearest(rows, args.rule, k=args.k)
        lines = [f"{score:5.1f}  {r.ruling:<6} {r.bead}  {r.text[:110]}" for score, r in found]
        return Result(
            True,
            "\n".join(lines) or "No past ruling is similar.",
            data={"nearest": [{"score": round(s, 2), **asdict(r)} for s, r in found]},
        )
    fixes = sum(r.ruling == FIX for r in rows)
    lines = [f"{len(rows)} past rulings ({fixes} fix, {len(rows) - fixes} accept) in {path(cfg)}"]
    lines += [f"  {r.ruling:<6} {r.bead:<12} {r.text[:100]}" for r in rows[-args.k :]]
    return Result(True, "\n".join(lines), data={"rulings": [asdict(r) for r in rows]})
