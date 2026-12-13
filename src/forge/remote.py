"""``pr`` ship mode: the GitHub remote.

forge itself pushes branches, opens pull requests and posts review comments,
so no session needs a token. It acts as one pinned GitHub account, whatever
account ``gh`` has active, and every remote action is checked against the list
of what each role may do.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from forge import actions, findings, gitops
from forge.api import Project
from forge.beads import Bead, Update
from forge.config import Config
from forge.findings import Review

# The only place that says what each role may do on the remote. An action that
# is not listed is not allowed. forge performs the coder's and the reviewer's
# actions on their behalf; the human approves and merges on GitHub.
ALLOWED: dict[str, frozenset[str]] = {
    "coder": frozenset({"push-branch", "push-branch-force-with-lease", "pr-create", "pr-view"}),
    "reviewer": frozenset({"pr-view", "pr-comment"}),
    "forge": frozenset({"pr-view", "fetch"}),
}
NEVER = "No agent pushes to the base branch, merges, approves, closes or labels a pull request."


class RemoteError(Exception):
    pass


class NotAllowed(RemoteError):
    pass


def check_allowed(role: str, action: str) -> None:
    if action not in ALLOWED.get(role, frozenset()):
        raise NotAllowed(f"the {role} may not do '{action}' on the remote. {NEVER}")


def ssh_target(url: str) -> tuple[str, str] | None:
    """(host, port) of an SSH remote URL, or None for HTTPS and local paths."""
    if url.startswith("ssh://"):
        rest = url[len("ssh://") :].split("@", 1)[-1].split("/", 1)[0]
        host, _, port = rest.partition(":")
        return host, port
    if re.match(r"^[^/@\s]+@[^/:\s]+:", url):
        return url.split("@", 1)[1].split(":", 1)[0], ""
    return None


def pin_account(cfg: Config) -> str:
    """The token of the configured GitHub account, after checking that pushes
    will go out as that account. Raises ``RemoteError`` with what to do."""
    account = cfg.ship.github_account
    if not account:
        raise RemoteError("ship.github_account is empty; pr mode needs the account the agents use")
    try:
        proc = subprocess.run(
            ["gh", "auth", "token", "--user", account],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        raise RemoteError("gh is not installed; pr mode needs the GitHub CLI") from None
    token = proc.stdout.strip()
    if proc.returncode != 0 or not token:
        raise RemoteError(
            f"gh has no token for the GitHub account {account}. Run 'gh auth login', log in as "
            f"{account}, then start forge again."
        )
    url = gitops.git(cfg.primary, "remote", "get-url", "origin", check=False).stdout.strip()
    target = ssh_target(url)
    if target is not None:
        host, port = target
        argv = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
        if port:  # only when the URL names one: -p overrides ~/.ssh/config
            argv += ["-p", port]
        # ssh -T exits 1 even when GitHub greets the key, so read the reply.
        reply = subprocess.run(
            [*argv, f"git@{host}"], capture_output=True, text=True, stdin=subprocess.DEVNULL
        )
        text = (reply.stdout + reply.stderr).strip()
        match = re.search(r"Hi ([^!]*)!", text)
        who = match.group(1) if match else "unknown"
        if who != account:
            raise RemoteError(
                f"git pushes to origin over SSH as '{who}', but ship.github_account is "
                f"'{account}'. ssh -T git@{host} replied: {text}"
            )
    return token


@dataclass
class PullRequest:
    number: int
    url: str
    state: str = "OPEN"  # OPEN, MERGED or CLOSED
    mergeable: str = ""  # MERGEABLE, CONFLICTING or UNKNOWN
    merged_sha: str = ""


class Remote:
    def __init__(self, project: Project, token: str) -> None:
        self.project = project
        self.cfg = project.cfg
        self._token = token

    def _env(self) -> dict[str, str]:
        return {**os.environ, "GH_TOKEN": self._token, "GIT_TERMINAL_PROMPT": "0"}

    def _run(
        self, role: str, action: str, argv: Sequence[str], *, text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run one remote command as ``role``, after checking it is allowed.
        Text goes in on stdin, so nothing in it is expanded by a shell."""
        check_allowed(role, action)
        proc = subprocess.run(
            list(argv),
            cwd=self.cfg.primary,
            env=self._env(),
            capture_output=True,
            text=True,
            input=text,
            stdin=None if text is not None else subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip().replace(self._token, "***")
            raise RemoteError(f"{' '.join(argv[:3])} failed: {detail}")
        return proc

    # ---- the coder's actions ----
    def push(self, branch: str, *, rewritten: bool = False) -> None:
        if branch == self.cfg.project.base:
            raise NotAllowed(f"no agent pushes to {branch}")
        if rewritten:
            self._run(
                "coder",
                "push-branch-force-with-lease",
                ["git", "push", "--force-with-lease", "origin", f"{branch}:{branch}"],
            )
        else:
            self._run("coder", "push-branch", ["git", "push", "origin", f"{branch}:{branch}"])

    def find_pr(self, branch: str, role: str = "coder") -> PullRequest | None:
        try:
            proc = self._run(
                role,
                "pr-view",
                ["gh", "pr", "view", branch, "--json", "number,url,state,mergeable,mergeCommit"],
            )
        except RemoteError:
            return None
        return _pr(_json(proc.stdout))

    def create_pr(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        proc = self._run(
            "coder",
            "pr-create",
            [
                "gh",
                "pr",
                "create",
                "--base",
                base,
                "--head",
                branch,
                "--title",
                title,
                "--body-file",
                "-",
            ],
            text=body,
        )
        url = (proc.stdout.strip().splitlines() or [""])[-1].strip()
        match = re.search(r"/pull/(\d+)", url)
        return PullRequest(number=int(match.group(1)) if match else 0, url=url)

    # ---- the reviewer's action ----
    def comment(self, number: int, body: str) -> None:
        self._run(
            "reviewer",
            "pr-comment",
            ["gh", "pr", "comment", str(number), "--body-file", "-"],
            text=body,
        )

    # ---- forge's own reads ----
    def view(self, number: int) -> PullRequest | None:
        try:
            proc = self._run(
                "forge",
                "pr-view",
                [
                    "gh",
                    "pr",
                    "view",
                    str(number),
                    "--json",
                    "number,url,state,mergeable,mergeCommit",
                ],
            )
        except RemoteError:
            return None
        return _pr(_json(proc.stdout))

    def fetch(self, base: str) -> None:
        self._run("forge", "fetch", ["git", "fetch", "--quiet", "origin", base])


def _json(text: str) -> Any:
    """gh's JSON output, or None when it printed something else (a warning, an
    upgrade notice, nothing)."""
    try:
        return json.loads(text or "null")
    except ValueError:
        start = text.find("{")
        if start < 0:
            return None
        try:
            return json.loads(text[start : text.rfind("}") + 1])
        except ValueError:
            return None


def _pr(data: Any) -> PullRequest | None:
    if not isinstance(data, dict) or not data.get("number"):
        return None
    merge = data.get("mergeCommit")
    sha = str(merge.get("oid")) if isinstance(merge, dict) else ""
    return PullRequest(
        merged_sha=sha if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha) else "",
        number=int(data["number"]),
        url=str(data.get("url") or ""),
        state=str(data.get("state") or "OPEN").upper(),
        mergeable=str(data.get("mergeable") or "").upper(),
    )


# ---- text ---------------------------------------------------------------------


def pr_body(project: Project, bead: Bead, summary: str, base: str, head: str) -> str:
    """The pull request description: bead line, summary, changes, criteria."""
    lines = [f"Bead: {bead.id}", "", "## Summary", "", summary.strip() or bead.title, ""]
    lines += ["## Changes", ""]
    try:
        files = gitops.changed_files(project.cfg.primary, base, head)
    except gitops.GitError:
        files = []
    lines += [f"- `{name}`" for name in files[:40]] or ["- (no files)"]
    if len(files) > 40:
        lines.append(f"- and {len(files) - 40} more")
    criteria = [c.strip() for c in bead.acceptance.splitlines() if c.strip()]
    if criteria:
        lines += ["", "## Acceptance criteria", ""]
        lines += [f"- [ ] {re.sub(r'^[-*] ', '', c)}" for c in criteria]
    return "\n".join(lines) + "\n"


VERDICTS = {
    "pass": "passed",
    "returned": "changes needed",
    "escalated": "escalated to {human}",
    "parked": "parked for {human}",
}


def review_comment(project: Project, bead: Bead, review: Review, verdict: str) -> str:
    """The review as a pull request comment, rendered from the stored findings."""
    cfg = project.cfg
    outcome = VERDICTS.get(verdict, verdict).format(human=cfg.project.human)
    blocking = review.blocking()
    others = [f for f in review.findings if not f.blocks]
    lines = [
        f"## Review by {cfg.agents.reviewer}: {outcome} (round {review.round})",
        "",
        f"{review.reviewer or 'review'}: {len(review.findings)} findings "
        f"({len(blocking)} blocking). Gate: passed on `{review.head[:9]}`.",
    ]
    if review.summary:
        lines += ["", review.summary]
    if review.question:
        lines += ["", f"**Question for {cfg.project.human}:** {review.question}"]
    if blocking:
        lines += ["", "### Blocking findings", ""]
        for index, f in enumerate(blocking, 1):
            lines.append(f"{index}. `{f.where()}`: {f.title}. {f.problem}")
            if f.ruling_reason:
                lines.append(f"   Judge: {f.ruling_reason}")
    lines += ["", "### Non-blocking findings", ""]
    if others:
        for f in others:
            why = f.ruling_reason or f.demoted
            lines.append(
                f"- [{f.severity}] `{f.where()}`: {f.title}"
                + (f" ({why})" if why else "")
                + (f" Follow-up: {f.follow_up}." if f.follow_up else "")
            )
    else:
        lines.append("- None")
    if review.acceptance:
        lines += ["", "### Acceptance evidence", "", "| # | Outcome | Evidence |", "|---|---|---|"]
        for row in review.acceptance:
            evidence = row.get("evidence", "").replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {row['criterion']} | {row['outcome'].replace('_', ' ')} | {evidence} |"
            )
    return "\n".join(lines) + "\n"


# ---- the steps the dispatcher runs ----------------------------------------------


def publish(remote: Remote, project: Project, bead: Bead) -> str:
    """Push the bead's branch and make sure its pull request exists.
    Returns what was done ("" if nothing was needed)."""
    store = project.store
    saved = store.bead_state(bead.id)
    branch = bead.metadata.get("forge.branch") or str(saved.get("branch") or "")
    head = str(saved.get("head") or "")
    if not branch or not head:
        return ""
    done: list[str] = []
    pushed = str(saved.get("pushed_head") or "")
    if pushed != head:
        rewritten = bool(pushed) and not gitops.is_ancestor(project.cfg.primary, pushed, head)
        remote.push(branch, rewritten=rewritten)
        store.set_bead_state(bead.id, pushed_head=head)
        done.append("pushed" + (" (after a rebase)" if rewritten else ""))
    if not saved.get("pr"):
        base = actions.base_of(project, bead)
        pr = remote.find_pr(branch)
        if pr is None or pr.state == "CLOSED":
            # None yet, or the old one was closed without merging: open one.
            summary_file = store.bead_dir(bead.id) / f"summary-r{max(bead.round, 1)}.md"
            summary = summary_file.read_text() if summary_file.exists() else ""
            pr = remote.create_pr(
                branch,
                base,
                f"{bead.title} [{bead.id}]",
                pr_body(project, bead, summary, base, head),
            )
            done.append(f"opened {pr.url}")
            project.tracker.update(bead.id, Update(note=f"Pull request opened: {pr.url}"))
        store.set_bead_state(bead.id, pr=pr.number, pr_url=pr.url)
    return ", ".join(done)


def post_review(remote: Remote, project: Project, bead: Bead, verdict: str) -> bool:
    """Post the current round's review as a comment, once per round and verdict."""
    store = project.store
    saved = store.bead_state(bead.id)
    number = saved.get("pr")
    review = findings.load(store.bead_dir(bead.id), max(bead.round, 1))
    key = f"commented_r{max(bead.round, 1)}"
    if not number or review is None or saved.get(key) == verdict:
        return False
    remote.comment(int(number), review_comment(project, bead, review, verdict))
    store.set_bead_state(bead.id, **{key: verdict})
    return True
