"""Structured review findings and the policy that decides what may block.

The reviewer reports findings as data. Code, not the reviewer, decides which
of them are *proposed* as blocking; the judge then rules on those. The policy:

* Only P0 can block. P1 (a real edge case inside the supported range) and P2
  (outside the supported range, or cannot really happen) never do.
* A P0 needs evidence and the spec line it relies on. Without either it is
  recorded as P1.
* From the second review on, a P0 may block only if it names a finding from
  the previous review that is still not fixed, or if it points at lines that
  changed since that review (a bug the fix introduced). Anything else is new
  scope and goes on the non-blocking list.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from forge.records import read_json, write_json_atomic

SEVERITIES = ("P0", "P1", "P2")
RULINGS = ("blocks", "not_blocking", "follow_up", "spec_question")
OUTCOMES = ("verified", "trusted", "not_verified")

# What the reviewer must return (JSON Schema draft-07, for --json-schema).
REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["summary", "acceptance", "findings"],
    "additionalProperties": False,
    "properties": {
        "summary": {"type": "string"},
        "acceptance": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["criterion", "outcome", "evidence"],
                "additionalProperties": False,
                "properties": {
                    "criterion": {"type": "string"},
                    "outcome": {"type": "string", "enum": list(OUTCOMES)},
                    "evidence": {"type": "string"},
                },
            },
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                # Every key is required (some engines insist); use "" or 0 for
                # "not applicable".
                "required": [
                    "file",
                    "line",
                    "severity",
                    "title",
                    "problem",
                    "evidence",
                    "spec",
                    "kind",
                    "refers_to",
                    "repro_file",
                ],
                "additionalProperties": False,
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                    "title": {"type": "string"},
                    "problem": {"type": "string"},
                    "evidence": {"type": "string"},
                    "spec": {"type": "string"},
                    "kind": {"type": "string", "enum": ["new", "unfixed", "regression"]},
                    "refers_to": {"type": "string"},
                    # A new test file that fails because of the finding ("" when
                    # a test cannot show it; the evidence then says why).
                    "repro_file": {"type": "string"},
                },
            },
        },
    },
}

RULINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["rulings", "question"],
    "additionalProperties": False,
    "properties": {
        "rulings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "ruling", "reason"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string"},
                    "ruling": {"type": "string", "enum": list(RULINGS)},
                    "reason": {"type": "string"},
                },
            },
        },
        "question": {"type": "string"},
    },
}


class FindingsError(ValueError):
    """The reviewer's output is not usable; the message says what is wrong."""


@dataclass
class Finding:
    id: str
    file: str
    line: int
    severity: str  # as recorded after the policy (a demoted P0 is P1 here)
    title: str
    problem: str
    evidence: str = ""
    spec: str = ""
    kind: str = "new"
    refers_to: str = ""
    round: int = 1
    reported_severity: str = ""  # what the reviewer said
    proposed: bool = False  # proposed as blocking, so the judge rules on it
    demoted: str = ""  # why a reported P0 does not block
    ruling: str = ""  # the judge's ruling, when there is one
    ruling_reason: str = ""
    follow_up: str = ""  # the bead filed for it, if any
    repro_file: str = ""  # the test file the reviewer wrote to prove it
    repro: str = ""  # what forge saw when it ran it: fails, passes, broken or missing
    repro_base: str = ""  # the same test on the base commit
    auto: bool = False  # ruled by forge from the test, not by the judge
    fallback_ruling: bool = False  # block conservatively, without teaching it as fact

    @property
    def blocks(self) -> bool:
        return self.ruling == "blocks"

    def where(self) -> str:
        return f"{self.file}:{self.line}" if self.line else self.file

    def one_line(self) -> str:
        return f"{self.id} [{self.severity}] {self.where()}: {self.title}"


@dataclass
class Review:
    """One review round of one bead, as stored on disk."""

    bead: str
    round: int
    head: str = ""
    base: str = ""
    reviewer: str = ""
    summary: str = ""
    acceptance: list[dict[str, str]] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    question: str = ""  # the judge's spec question, if any
    submitted_at: str = ""
    judged: bool = False

    def proposed(self) -> list[Finding]:
        return [f for f in self.findings if f.proposed]

    def for_judge(self) -> list[Finding]:
        """The proposed findings a test did not already settle."""
        return [f for f in self.findings if f.proposed and not f.auto]

    def blocking(self) -> list[Finding]:
        return [f for f in self.findings if f.blocks]

    def non_blocking(self) -> list[Finding]:
        return [f for f in self.findings if not f.blocks and f.ruling != "spec_question"]

    def get(self, finding_id: str) -> Finding | None:
        return next((f for f in self.findings if f.id == finding_id), None)


def parse(data: Any, *, bead: str, round_no: int) -> Review:
    """Validate the reviewer's output and turn it into a ``Review``.

    Raises ``FindingsError`` naming the first problem, so a reviewer that
    submits a file can fix it in the same session.
    """
    if not isinstance(data, dict):
        raise FindingsError("expected a JSON object with 'summary' and 'findings'")
    raw = data.get("findings")
    if not isinstance(raw, list):
        raise FindingsError("'findings' must be a list (an empty list when there are none)")
    findings: list[Finding] = []
    for index, item in enumerate(raw, 1):
        where = f"findings[{index - 1}]"
        if not isinstance(item, dict):
            raise FindingsError(f"{where}: expected an object")
        severity = str(item.get("severity", "")).upper()
        if severity not in SEVERITIES:
            raise FindingsError(f"{where}.severity: must be P0, P1 or P2 (got {severity!r})")
        for key in ("file", "title", "problem"):
            if not str(item.get(key, "")).strip():
                raise FindingsError(f"{where}.{key}: required")
        line = item.get("line", 0)
        try:
            line_no = int(line or 0)
        except (TypeError, ValueError):
            raise FindingsError(f"{where}.line: must be a number (got {line!r})") from None
        kind = str(item.get("kind") or "new")
        if kind not in ("new", "unfixed", "regression"):
            kind = "new"
        findings.append(
            Finding(
                id=f"r{round_no}-{index}",
                file=str(item["file"]).strip(),
                line=max(line_no, 0),
                severity=severity,
                reported_severity=severity,
                title=" ".join(str(item["title"]).split()),
                problem=str(item["problem"]).strip(),
                evidence=str(item.get("evidence") or "").strip(),
                spec=str(item.get("spec") or "").strip(),
                kind=kind,
                refers_to=str(item.get("refers_to") or "").strip(),
                repro_file=str(item.get("repro_file") or "").strip(),
                round=round_no,
            )
        )
    acceptance = []
    for item in data.get("acceptance") or []:
        if isinstance(item, dict) and item.get("criterion"):
            outcome = str(item.get("outcome", "not_verified"))
            acceptance.append(
                {
                    "criterion": str(item["criterion"]),
                    "outcome": outcome if outcome in OUTCOMES else "not_verified",
                    "evidence": str(item.get("evidence") or ""),
                }
            )
    return Review(
        bead=bead,
        round=round_no,
        summary=str(data.get("summary") or "").strip(),
        acceptance=acceptance,
        findings=findings,
        submitted_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    )


def apply_policy(
    review: Review,
    previous: Review | None,
    changed: dict[str, list[tuple[int, int]]] | None,
) -> Review:
    """Decide which findings are proposed as blocking.

    ``previous`` is the last review of this bead (None in the first round) and
    ``changed`` the line ranges, per file, that differ between the commit it
    reviewed and the commit under review now.
    """
    earlier = {f.id: f for f in previous.findings} if previous else {}
    for finding in review.findings:
        finding.proposed = False
        finding.demoted = ""
        if finding.reported_severity != "P0":
            continue
        if not finding.evidence:
            _demote(finding, "no evidence given (a test, a repro or the exact input)")
            continue
        if not finding.spec:
            _demote(finding, "no spec line or acceptance criterion named")
            continue
        if previous is not None:
            reason = _later_round_reason(finding, earlier, changed or {})
            if reason:
                _demote(finding, reason)
                continue
        finding.proposed = True
    return review


def _demote(finding: Finding, reason: str) -> None:
    finding.severity = "P1"
    finding.demoted = reason


def _later_round_reason(
    finding: Finding,
    earlier: dict[str, Finding],
    changed: dict[str, list[tuple[int, int]]],
) -> str:
    """Why a P0 from a later round may not block, or "" if it may."""
    target = earlier.get(finding.refers_to)
    if target is not None and target.file != finding.file:
        # "Unfixed" means the same problem in the same place. A finding in
        # another file that only borrows the id is a new finding.
        target = None
        finding.refers_to = ""
    if target is not None and (target.blocks or target.ruling == "spec_question"):
        finding.kind = "unfixed"
        return ""
    if target is not None:
        # Raising a finding again that was already ruled not to block does not
        # make it block, wherever it points.
        return f"refers to {target.id}, which was not a blocking finding"
    if _in_changed(finding, changed):
        finding.kind = "regression"
        return ""
    if finding.refers_to:
        return f"refers to {finding.refers_to}, which is not a finding of the previous review"
    return (
        "new in a later round: it is not an unfixed finding of the previous review and not in "
        "lines changed since it"
    )


def _in_changed(finding: Finding, changed: dict[str, list[tuple[int, int]]]) -> bool:
    ranges = changed.get(finding.file)
    if ranges is None:
        return False
    if not finding.line:
        return True  # the file changed and the finding names no line
    return any(start - 3 <= finding.line <= end + 3 for start, end in ranges)


def apply_rulings(review: Review, data: Any) -> Review:
    """Record the judge's rulings on the proposed findings.

    A proposed finding the judge did not rule on stays blocking: sending one
    finding too many to the coder costs less than merging a real bug.
    """
    if not isinstance(data, dict) or not isinstance(data.get("rulings"), list):
        raise FindingsError("expected a JSON object with a 'rulings' list")
    by_id: dict[str, dict[str, Any]] = {}
    for item in data["rulings"]:
        if isinstance(item, dict) and item.get("id"):
            by_id[str(item["id"])] = item
    for finding in review.for_judge():
        item = by_id.get(finding.id)
        finding.fallback_ruling = item is None or str(item.get("ruling", "")) not in RULINGS
        if item is None:
            finding.ruling = "blocks"
            finding.ruling_reason = "the judge gave no ruling on this finding"
            continue
        ruling = str(item.get("ruling", ""))
        if ruling not in RULINGS:
            ruling = "blocks"
        finding.ruling = ruling
        finding.ruling_reason = " ".join(str(item.get("reason") or "").split())
    review.question = str(data.get("question") or "").strip()
    review.judged = True
    return review


# ---- storage ----------------------------------------------------------------


def path_for(bead_dir: Path, round_no: int) -> Path:
    return bead_dir / f"findings-r{round_no}.json"


def save(bead_dir: Path, review: Review) -> Path:
    path = path_for(bead_dir, review.round)
    write_json_atomic(path, asdict(review))
    return path


def load(bead_dir: Path, round_no: int) -> Review | None:
    data = read_json(path_for(bead_dir, round_no))
    if not isinstance(data, dict):
        return None
    findings = [Finding(**f) for f in data.pop("findings", [])]
    return Review(findings=findings, **data)


def supersede(bead_dir: Path, round_no: int) -> bool:
    """Set a round's stored review aside, so that the round is reviewed again
    instead of being concluded from what is on disk. True if there was one."""
    path = path_for(bead_dir, round_no)
    if not path.exists():
        return False
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path.rename(path.with_name(f"superseded-r{round_no}-{stamp}.json"))
    return True


def load_all(bead_dir: Path) -> list[Review]:
    reviews = []
    for path in sorted(bead_dir.glob("findings-r*.json")):
        try:
            number = int(path.stem.split("-r")[-1])
        except ValueError:
            continue
        review = load(bead_dir, number)
        if review is not None:
            reviews.append(review)
    return sorted(reviews, key=lambda r: r.round)


def latest(bead_dir: Path, before: int | None = None) -> Review | None:
    """The newest stored review, or the newest one before round ``before``."""
    reviews = [r for r in load_all(bead_dir) if before is None or r.round < before]
    return reviews[-1] if reviews else None


def non_blocking_list(bead_dir: Path) -> list[Finding]:
    """Every finding of every round that did not block and has no follow-up
    bead yet: the list the human sees at merge."""
    return [
        f
        for review in load_all(bead_dir)
        for f in review.findings
        if not f.blocks and f.ruling != "spec_question" and not f.follow_up
    ]


def render(findings: list[Finding], *, detail: bool = True) -> str:
    """Findings as Markdown, for briefs, notes and pull request comments."""
    lines: list[str] = []
    for f in findings:
        lines.append(f"- **{f.id}** [{f.severity}] `{f.where()}`: {f.title}")
        if not detail:
            continue
        lines.append(f"  - Problem: {f.problem}")
        if f.evidence:
            lines.append(f"  - Evidence: {f.evidence}")
        if f.repro:
            shown = {
                "fails": "forge ran the reviewer's test: it fails on this change",
                "passes": "forge ran the reviewer's test: it passes, so it proves nothing",
                "broken": "the reviewer's test could not be run",
                "missing": "the reviewer named a test file that does not exist",
            }.get(f.repro, f.repro)
            base = {
                "passes": "; it passes on the base (the change broke it)",
                "fails": "; it fails on the base too (not caused by this change)",
                "broken": "; it cannot run on the base (it tests new behaviour)",
            }.get(f.repro_base, "")
            lines.append(f"  - Proof: {shown}{base} (`{f.repro_file}`)")
        if f.spec:
            lines.append(f"  - Spec: {f.spec}")
        if f.ruling_reason:
            lines.append(f"  - Ruling ({f.ruling}): {f.ruling_reason}")
        elif f.demoted:
            lines.append(f"  - Not blocking: {f.demoted}")
    return "\n".join(lines)
