"""Run a plan's checks: bounded, local, read-only, on a disposable copy.

Nothing here can change a project or reach an account. A sample is copied to
a temporary folder that is made read-only and removed afterwards. Each check
is one registered probe in its own process with a time limit, and the number
of checks has a limit too. What a probe returns is recorded as it is; a
timeout, an error and a source that could not be reached are recorded as that
and never as a result.

A look can say that it is incomplete (a folder still closed). When the plan
allows it (``deepen``), the runner looks again, deeper, within the same limit.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from forge.discovery import probes
from forge.records import now_iso

MAX_FILES = 200
MAX_BYTES = 2_000_000
MAX_CHECKS = 8
TIME_LIMIT = 5.0
# What a person may raise the two limits to.
MOST_CHECKS = 30
MOST_TIME = 60.0
MAX_MEASURE = 400_000
# -P: the sample's folder is the working directory and must not be importable.
CHILD = [sys.executable, "-P", "-m", "forge.discovery.probes"]


class SampleError(Exception):
    pass


def _too_large() -> SampleError:
    return SampleError(
        f"The sample is too large (more than {MAX_FILES} files and folders, or "
        f"{MAX_BYTES // 1_000_000 or 1} MB). Cut it down to what the question needs."
    )


SAFE_DIRECTORY_READS = (
    os.open in os.supports_dir_fd and os.scandir in os.supports_fd and hasattr(os, "O_NOFOLLOW")
)


def snapshot(sample: Path) -> dict[str, bytes]:
    """Every file of the sample by its place, with its content, or why the
    sample cannot be used.

    One bounded pass does the checking and the reading. It stops at the first
    entry or byte over the limit, and it opens nothing through a link, so what
    was checked is exactly what is looked at afterwards.
    """
    if not SAFE_DIRECTORY_READS:
        raise SampleError("This platform cannot safely read a sample folder. No sample was opened.")
    if not sample.is_dir() or sample.is_symlink():
        raise SampleError(f"{sample.name or sample} is not a folder with a sample in it.")
    found: dict[str, bytes] = {}
    entries, budget = 0, MAX_BYTES
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    folder = os.O_RDONLY | nofollow | getattr(os, "O_DIRECTORY", 0)
    # Each folder is held open and its subfolders are opened from it, by name
    # and never through a link, so a folder that is swapped for a link while
    # the sample is read leads nowhere. A file must be the very one listed.
    try:
        stack = [(sample, os.open(sample, folder))]
    except OSError as exc:
        raise SampleError(f"{sample.name or sample} is not a folder with a sample in it.") from exc
    try:
        while stack:
            where, here = stack.pop()
            try:
                with os.scandir(here) as listing:
                    for entry in listing:
                        entries += 1
                        if entries > MAX_FILES:
                            raise _too_large()
                        path = where / entry.name
                        place = path.relative_to(sample).as_posix()
                        if entry.is_symlink():
                            raise SampleError(
                                f"{place} is a link. A sample must hold its own files."
                            )
                        if entry.is_dir(follow_symlinks=False):
                            try:
                                stack.append((path, os.open(entry.name, folder, dir_fd=here)))
                            except OSError as exc:
                                raise SampleError(
                                    f"{place} could not be read as an ordinary folder."
                                ) from exc
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            raise SampleError(f"{place} is not an ordinary file.")
                        try:
                            listed = entry.stat(follow_symlinks=False)
                            # Never wait: a pipe put in its place would block for ever.
                            fd = os.open(path, os.O_RDONLY | nofollow | os.O_NONBLOCK)
                        except OSError as exc:
                            # Swapped for a link since it was listed.
                            raise SampleError(
                                f"{place} could not be read as an ordinary file."
                            ) from exc
                        with os.fdopen(fd, "rb") as handle:
                            opened = os.fstat(handle.fileno())
                            if not stat.S_ISREG(opened.st_mode) or (
                                opened.st_dev,
                                opened.st_ino,
                            ) != (listed.st_dev, listed.st_ino):
                                raise SampleError(f"{place} could not be read as an ordinary file.")
                            data = handle.read(budget + 1)
                        if len(data) > budget:
                            raise _too_large()
                        budget -= len(data)
                        found[place] = data
            finally:
                os.close(here)
    finally:
        for _, left in stack:
            os.close(left)
    return dict(sorted(found.items()))


def files_of(sample: Path) -> list[Path]:
    """The sample's files, or why it cannot be used."""
    return [sample / place for place in snapshot(sample)]


def _digest(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for place, data in files.items():
        digest.update(place.encode() + b"\0")
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()


def fingerprint(sample: Path) -> str:
    """One hash over every file's place and content: the version of the input."""
    return _digest(snapshot(sample))


def _lock(root: Path, mode_dir: int, mode_file: int) -> None:
    for folder, _, files in os.walk(root, topdown=False):
        for name in files:
            path = Path(folder) / name
            if not path.is_symlink():  # never reach through a link
                os.chmod(path, mode_file)
        if not Path(folder).is_symlink():
            os.chmod(folder, mode_dir)


@contextmanager
def disposable(sample: Path) -> Iterator[Path]:
    """A read-only copy of the sample that is gone afterwards. The copy is
    written from the one checked reading of the sample."""
    files = snapshot(sample)
    root = Path(tempfile.mkdtemp(prefix="forge-look-"))
    copy = root / "sample"
    copy.mkdir()
    try:
        for place, data in files.items():
            target = copy / place
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        _lock(copy, 0o555, 0o444)
        yield copy
    finally:
        _lock(copy, 0o755, 0o644)
        shutil.rmtree(root, ignore_errors=True)


def clean(value: Any, limit: int = 160) -> str:
    """Text from a sample or a probe, as one printable line."""
    text = "".join(c if c.isprintable() else " " for c in str(value))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _env() -> dict[str, str]:
    # Nothing of the caller's environment reaches a probe: no tokens, no settings.
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def _row(check: dict[str, Any], status: str, detail: str = "", **more: Any) -> dict[str, Any]:
    return {
        "check": check["id"],
        "probe": check["probe"],
        "args": check["args"],
        "follow_up_of": check.get("follow_up_of", ""),
        "status": status,
        "items": [],
        # What a measuring probe returned, as it returned it.
        "measure": None,
        "note": "",
        "more": None,
        "ready": True,
        # Whether a probe was started at all: a check can be answered without one.
        "ran": False,
        "detail": detail,
        "seconds": 0.0,
        "at": now_iso(),
        **more,
    }


def one(check: dict[str, Any], copy: Path, time_limit: float) -> dict[str, Any]:
    """One probe in its own process. Always returns an observation row."""
    began = time.monotonic()

    def row(status: str, detail: str = "", **more: Any) -> dict[str, Any]:
        # A message may name the temporary copy: that path means nothing to a reader.
        detail = detail.replace(str(copy), "the sample")
        took = round(time.monotonic() - began, 3)
        return _row(check, status, detail, **{"seconds": took, "ran": True, **more})

    request = json.dumps({"sample": str(copy), "args": check["args"]})
    try:
        done = subprocess.run(
            [*CHILD, check["probe"]],
            input=request,
            capture_output=True,
            text=True,
            timeout=time_limit,
            cwd=copy,
            env=_env(),
        )
    except subprocess.TimeoutExpired:
        return row("timeout", f"stopped at the time limit of {time_limit:g} s")
    except OSError as exc:
        return row("failed", clean(exc.strerror or exc))
    if done.returncode != 0:
        lines = done.stderr.strip().splitlines()
        return row("failed", clean(lines[-1] if lines else f"exit code {done.returncode}", 300))
    try:
        result = json.loads(done.stdout)
        if "blocked" in result:
            return row("blocked", clean(result["blocked"], 300))
        if isinstance(result.get("measure"), dict):
            if len(done.stdout) > MAX_MEASURE:
                return row("failed", "the measurement is too large to keep")
            return row("observed", measure=result["measure"], note=clean(result.get("note", "")))
        # Ids and folders are kept exactly as the probe gave them: they are
        # compared, and shortening one could make two items look like one.
        items = [{"id": i["id"], "path": i["path"]} for i in result["items"]]
        if not all(isinstance(v, str) for item in items for v in item.values()):
            raise TypeError("an id or a path is not text")
        more = result.get("more")
        deeper = None
        if more:
            args = probes.arguments(check["probe"], more["args"]) if more["args"] else None
            deeper = {"why": clean(more["why"]), "args": None if isinstance(args, str) else args}
        ready = result.get("ready", True) is True
    except (ValueError, KeyError, TypeError):
        return row("failed", "the probe's answer could not be read")
    if len(items) > probes.MAX_ITEMS:
        # A list cut short could not show that nothing is missing.
        return row(
            "failed",
            f"too many items to compare ({len(items)}; at most {probes.MAX_ITEMS} in one look)",
        )
    return row(
        "observed", items=items, note=clean(result.get("note", "")), more=deeper, ready=ready
    )


def progress(row: dict[str, Any]) -> str:
    if row["status"] != "observed":
        return f"{row['check']}: {row['status'].replace('_', ' ')} · {row['detail']}"
    if row.get("measure") is not None:
        text = f"{row['check']}: {row['note'] or 'measured'}"
    else:
        count = len(row["items"])
        text = f"{row['check']}: {count} item{'' if count == 1 else 's'}"
        if row["note"]:
            text += f" · {row['note']}"
    return f"{text} ({row['seconds']:.2f} s)"


def _again(
    check: dict[str, Any], seen: tuple[str, dict[str, Any]] | None, before: str
) -> dict[str, Any] | None:
    """The row of the first look, when this check is that look on the same files."""
    if seen is None or seen[0] != before:
        return None
    row = seen[1]
    same = (row["check"], row["probe"], row["args"]) == (check["id"], check["probe"], check["args"])
    return json.loads(json.dumps(row)) if same else None


def first(
    check: dict[str, Any], sample: Path, time_limit: float = TIME_LIMIT
) -> tuple[str, dict[str, Any]]:
    """One look before there is a plan, so that a plan can be drafted from what
    the sample holds: the fingerprint of what was looked at, and the row."""
    with disposable(sample) as copy:
        before = fingerprint(copy)
        row = one(check, copy, time_limit)
        if fingerprint(copy) != before:
            row = _row(check, "failed", "the probe changed its input; result discarded", ran=True)
    return before, row


def run(
    plan: dict[str, Any],
    sample: Path | None,
    *,
    max_checks: int = MAX_CHECKS,
    time_limit: float = TIME_LIMIT,
    each: Callable[[list[dict[str, Any]], list[dict[str, Any]]], None] | None = None,
    seen: tuple[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Every check that was considered (follow-ups included), what each observed,
    and the snapshot that was looked at: how many files, and their fingerprint.
    ``each`` is called after every check with all of them so far. ``seen`` is
    a first look that was already taken (``first``), with the fingerprint of
    what it looked at: it is used again only for exactly the same files and
    the same check."""
    checks: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    queue = deque(plan["checks"])
    started = 0
    spoiled = False

    def loop(copy: Path | None, before: str) -> None:
        nonlocal started, spoiled
        while queue:
            check = queue.popleft()
            if not check["probe"]:
                row = _row(check, "not_run", f"a person has to look: {check['needs']}")
            elif copy is None:
                row = _row(check, "blocked", "no sample was given to look at")
            elif spoiled:
                row = _row(check, "not_run", "an earlier probe changed the copy of the sample")
            elif started >= max_checks:
                row = _row(check, "not_run", f"the limit of {max_checks} checks was reached")
            elif took := _again(check, seen, before):
                started += 1
                row = took
            else:
                started += 1
                row = one(check, copy, time_limit)
                if fingerprint(copy) != before:
                    spoiled = True
                    row = _row(
                        check, "failed", "the probe changed its input; result discarded", ran=True
                    )
                deeper = row["more"]
                if check.get("deepen") and deeper and deeper["args"] is not None:
                    root = check.get("root", check["id"])
                    step = check.get("step", 1) + 1
                    queue.appendleft(
                        {
                            "id": f"{root}.{step}",
                            "root": root,
                            "step": step,
                            "follow_up_of": check["id"],
                            "question": f"Look deeper: {deeper['why']}.",
                            "via": check["via"],
                            "tests": "",
                            "probe": check["probe"],
                            "args": deeper["args"],
                            "prediction": "",
                            "expect": None,
                            "needs": "",
                            "deepen": True,
                        }
                    )
            checks.append(check)
            rows.append(row)
            if each:
                each(checks, rows)

    if sample is None:
        loop(None, "")
        return checks, rows, None
    with disposable(sample) as copy:
        # The fingerprint is of the copy: an edit to the sample during the run
        # changes neither what is looked at nor what the report says it was.
        before = fingerprint(copy)
        looked_at: dict[str, Any] = {"files": len(files_of(copy)), "fingerprint": before}
        loop(copy, before)
    return checks, rows, looked_at
