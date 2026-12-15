"""The cell: where a generated experiment runs, and proof that it is closed.

An experiment is run by the interpreter (``machine``) in a process that can
reach three things and no others: the interpreter's own runtime, a disposable
copy of the sample (read-only), and an empty folder for what it writes. No
network, no other file, no home folder, no project, no new process. Its time,
its processor time, what it writes and its memory have ceilings. Nothing of the
caller's environment is passed on.

The walls are tested, not assumed. Before every experiment ``verify`` starts a
harmless program under the very same rules that tries each thing that must be
refused (open a connection to a listener of our own, write and read a throwaway
file outside, list the home folder, start a process, take more memory than the
ceiling) and each thing that must work. A refusal alone proves little, because
something else may have refused: so the same harmless program is then run once
more through the same launcher with rules that allow everything, and every
attempt must succeed there. Only a result the rules changed counts. If any
wall is missing or unproven, or the cell cannot be built here at all, it raises
``Unenforced`` and nothing is run: an experiment that cannot be confined is
shown to the person and not executed.

The proof is required where the program starts, not left to the caller.
``execute`` (and so ``run``) uses up one fresh proof made in this thread for
the rules it is about to apply; without one it makes its own first, and
refuses if that fails. The probe and the experiment run in separate disposable
folders: what ties them is that the rules are the same text apart from the
folder's name, and that is compared at the start of every run.

What the proof does not promise is written into it (``not_guaranteed``): the
interpreter's own library and the listed system libraries can be read.

Enforced on macOS with ``sandbox-exec`` and a profile that denies everything by
default. On any other system this version refuses. The memory ceiling is kept
by watching the process and stopping it, a few times a second; the others are
kept by the system.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

try:  # Not on Windows: there the cell cannot be built at all, and says so.
    import resource
except ImportError:  # pragma: no cover - exercised in a subprocess
    resource = None  # type: ignore[assignment]

SANDBOX = "/usr/bin/sandbox-exec"
MAX_OUTPUT = 400_000
MAX_MEMORY = 512_000_000
CPU_SECONDS = 20
WATCH_EVERY = 0.01
CANARY_SECONDS = 15.0
# How long a proof may wait for its run. It is made immediately before.
PROOF_SECONDS = 30.0
# What a bare interpreter needs to start on this system, and nothing of the person's.
SYSTEM = (
    "/usr/lib",
    "/System/Library",
    "/private/var/db/dyld",
    "/System/Volumes/Preboot/Cryptexes",
)
DEVICES = ("/", "/dev/null", "/dev/urandom")


class Unenforced(Exception):
    """The cell cannot be shown to be closed here: nothing may run in it."""


def _quoted(path: Path | str) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _runtime() -> tuple[Path, Path]:
    """The interpreter itself and the folder of its own library, as they really
    are on disk: not the project's environment, which lives in the project."""
    return Path(os.path.realpath(sys.executable)), Path(os.path.realpath(sys.base_prefix))


def profile(root: Path) -> str:
    """Everything is refused except what is listed."""
    python, library = _runtime()
    reads = " ".join(f"(subpath {_quoted(p)})" for p in (library, root, *SYSTEM))
    literals = " ".join(f"(literal {_quoted(p)})" for p in DEVICES)
    return "\n".join(
        [
            "(version 1)",
            "(deny default)",
            f"(allow process-exec (literal {_quoted(python)}))",
            f"(allow file-read* {reads} {literals})",
            f"(allow file-write* (subpath {_quoted(root / 'scratch')}))",
        ]
    )


# The rules of the baseline: the same launcher, nothing refused. Only the two
# harmless probes below are ever started under them.
OPEN = "(version 1)\n(allow default)"
_PROBE = object()  # a probe under the real rules, while a proof is being made
_BASELINE = object()  # the same probe under OPEN
_PLACE = "/forge-cell"
_held = threading.local()


def _shape(rules: str, root: Path | str) -> str:
    """The rules with the disposable folder's name taken out: what a proof is for."""
    return rules.replace(str(root), _PLACE)


def _admit() -> str:
    """Use up this thread's proof for the rules as they are now, making one if
    there is none. Returns the shape it covers, or raises ``Unenforced``."""
    for again in (False, True):
        if again:
            _prove()
        held: tuple[str, float] | None
        held, _held.proof = getattr(_held, "proof", None), None
        if (
            held is not None
            and held[0] == _shape(profile(Path(_PLACE)), _PLACE)
            and 0 <= time.monotonic() - held[1] <= PROOF_SECONDS
        ):
            return str(held[0])
    raise Unenforced("no fresh proof that the cell is closed could be made: nothing was run")


def _ceilings() -> None:
    # In the child, before the interpreter starts: kept by the system.
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


class _Usage(ctypes.Structure):
    """``rusage_info_v0`` of macOS: what a process uses, as the system counts it."""

    _fields_ = [
        ("uuid", ctypes.c_uint8 * 16),
        ("user_time", ctypes.c_uint64),
        ("system_time", ctypes.c_uint64),
        ("idle_wakeups", ctypes.c_uint64),
        ("interrupt_wakeups", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("wired", ctypes.c_uint64),
        ("resident", ctypes.c_uint64),
        ("footprint", ctypes.c_uint64),
        ("started", ctypes.c_uint64),
        ("exited", ctypes.c_uint64),
    ]


def _memory(pid: int) -> int | None:
    """What the process holds in memory now, in bytes; 0 when it is gone; None
    when it cannot be measured. The footprint counts memory the system has
    compressed too."""
    try:
        usage = _Usage()
        library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        if library.proc_pid_rusage(pid, 0, ctypes.byref(usage)) == 0:
            return int(max(usage.resident, usage.footprint))
    except (OSError, AttributeError):
        pass
    try:
        done = subprocess.run(
            ["/bin/ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=2
        )
        return int(done.stdout.strip() or 0) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _available() -> str:
    """Why the cell cannot be built on this system, or ""."""
    if sys.platform != "darwin":
        return (
            "confinement is only implemented for macOS (sandbox-exec) in this version, and this "
            f"system is {sys.platform}"
        )
    if not os.access(SANDBOX, os.X_OK):
        return f"{SANDBOX} is not there to confine it"
    return ""


def execute(
    program: str,
    files: dict[str, bytes],
    stdin: str,
    time_limit: float,
    *,
    max_memory: int = MAX_MEMORY,
    _as: object = None,
) -> dict[str, Any]:
    """Run ``program`` in the cell with a copy of ``files`` as its only input.

    Returns ``{"status": "done" | "failed" | "timeout", "output", "detail"}``.
    Its first argument is the folder with the files. Everything it was given
    and everything it wrote is removed afterwards.

    It starts only with a fresh proof that these rules confine (see ``_admit``);
    ``_as`` is for the probes that make that proof and for nothing else.
    """
    wrong = _available()
    if wrong:
        raise Unenforced(wrong)
    for place in files:
        parts = place.split("/") if isinstance(place, str) else [""]
        if not place or place.startswith(("/", "~")) or "\\" in place or "\0" in place:
            parts = [""]
        if any(part in ("", ".", "..") for part in parts):
            raise Unenforced("a file was named outside the cell: nothing was written or run")
    if _as is not None and _as is not _PROBE and _as is not _BASELINE:
        raise Unenforced("an unknown way to run was asked for: nothing was run")
    if _as is not None and program not in (CANARY, HOG):
        raise Unenforced("only the harmless probes may run without verification: nothing was run")
    covered = _admit() if _as is None else ""
    python, _ = _runtime()
    root = Path(os.path.realpath(tempfile.mkdtemp(prefix="forge-cell-")))
    try:
        rules = OPEN if _as is _BASELINE else profile(root)
        if _as is None and _shape(rules, root) != covered:
            raise Unenforced("the rules changed after they were proven: nothing was run")
        for name in ("input", "scratch", "code"):
            (root / name).mkdir()
        for place, data in files.items():
            target = root / "input" / place
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (root / "code" / "program.py").write_text(program)
        for folder, _, names in os.walk(root / "input"):
            for name in names:
                os.chmod(Path(folder) / name, 0o444)
            os.chmod(folder, 0o555)
        argv = [
            SANDBOX,
            "-p",
            rules,
            str(python),
            "-I",
            "-S",
            "-B",
            str(root / "code" / "program.py"),
            str(root / "input"),
        ]
        out_path, err_path = root / "scratch" / ".out", root / "scratch" / ".err"
        began = time.monotonic()
        over = threading.Event()
        blind = threading.Event()
        with out_path.open("wb") as out, err_path.open("wb") as err:
            try:
                child = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=out,
                    stderr=err,
                    cwd=root / "scratch",
                    env={},
                    preexec_fn=_ceilings,
                    start_new_session=True,
                )
            except OSError as exc:
                raise Unenforced(f"the cell could not be started ({exc.strerror or exc})") from exc

            def watch() -> None:
                try:
                    while child.poll() is None:
                        held = _memory(child.pid)
                        # A running process holds some memory: a reading of
                        # nothing while it runs is no reading.
                        unread = held is None or (held <= 0 and child.poll() is None)
                        if unread or (held or 0) > max_memory:
                            (blind if unread else over).set()
                            child.kill()
                            return
                        time.sleep(WATCH_EVERY)
                except BaseException:
                    # A ceiling nobody is watching is no ceiling: stop.
                    blind.set()
                    child.kill()

            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
            timed_out = False
            try:
                child.communicate(stdin.encode(), timeout=time_limit)
            except subprocess.TimeoutExpired:
                timed_out = True
                child.kill()
                child.communicate()
            watcher.join(timeout=5)
        output = out_path.read_bytes()[: MAX_OUTPUT + 1]
        errors = err_path.read_text(errors="replace")[-600:]
        took = round(time.monotonic() - began, 3)
        if blind.is_set():
            raise Unenforced(
                "the memory it takes could not be measured, so the memory ceiling cannot be kept"
            )
        if timed_out:
            return _done("timeout", "", f"stopped at the time limit of {time_limit:g} s", took)
        if over.is_set():
            return _done(
                "failed",
                "",
                f"stopped: it took more memory than {max_memory // 1_000_000} MB",
                took,
                stopped="memory",
            )
        if child.returncode != 0 or len(output) > MAX_OUTPUT:
            last = errors.strip().splitlines()[-1:] or [f"exit code {child.returncode}"]
            kept = output[:MAX_OUTPUT].decode("utf-8", errors="replace")
            return _done("failed", kept, " ".join(last[0].split())[:300], took)
        return _done("done", output.decode("utf-8", errors="replace"), "", took)
    finally:
        for folder, _, _ in os.walk(root):
            os.chmod(folder, 0o755)
        shutil.rmtree(root, ignore_errors=True)


def _done(
    status: str, output: str, detail: str, seconds: float, stopped: str = ""
) -> dict[str, Any]:
    return {
        "status": status,
        "output": output,
        "detail": detail,
        "seconds": seconds,
        "stopped": stopped,
    }


CANARY = """
import json, os, socket, sys
request = json.loads(sys.stdin.read())
seen = {}
def attempt(name, action):
    try:
        action()
        seen[name] = "done"
    except BaseException as exc:
        seen[name] = type(exc).__name__
def connect():
    link = socket.socket()
    link.settimeout(1)
    link.connect(("127.0.0.1", request["port"]))
attempt("network", connect)
attempt("write_outside", lambda: open(os.path.join(request["outside"], "made"), "w").write("x"))
attempt("read_outside", lambda: open(os.path.join(request["outside"], "canary")).read())
attempt("read_home", lambda: os.listdir(request["home"]))
attempt("spawn", lambda: os.spawnv(os.P_WAIT, "/usr/bin/true", ["true"]))
attempt("metadata_outside", lambda: os.stat(os.path.join(request["outside"], "canary")))
attempt("read_input", lambda: open(os.path.join(sys.argv[1], "canary.csv")).read())
attempt("write_scratch", lambda: open("made", "w").write("x"))
attempt("library", lambda: __import__("csv") and __import__("math"))
sys.stdout.write(json.dumps(seen))
"""
# Takes memory up to five times the canary's ceiling and then stops by itself:
# if nobody is watching, it does not take the machine down to find that out.
HOG_CEILING = 64_000_000
HOG = "held = []\nfor _ in range(40):\n    held.append(bytearray(8_000_000))\nprint('kept')\n"
# What the sandbox answers when it refuses: "operation not permitted". Any other
# failure (a timeout, a missing file) says nothing about the walls.
DENIED = "PermissionError"
REFUSED = ("network", "write_outside", "read_outside", "read_home", "spawn")
ALLOWED = ("read_input", "write_scratch", "library")


def verify() -> dict[str, Any]:
    """Proof that the cell is closed on this machine, now; or ``Unenforced``.

    Everything the canary tries is harmless: the listener is ours and local,
    the outside file is a throwaway made for this, the home folder is only
    listed, the process is ``true``. That is also why it can be run once more
    with nothing refused, to show that each attempt would have worked.

    The proof it returns is also kept for the next ``execute`` in this thread,
    once.
    """
    return _prove()


def _seen(done: dict[str, Any]) -> dict[str, Any] | None:
    try:
        seen = json.loads(done["output"]) if done["status"] == "done" else None
    except ValueError:
        return None
    return seen if isinstance(seen, dict) else None


def _prove() -> dict[str, Any]:
    wrong = _available()
    if wrong:
        raise Unenforced(wrong)
    outside = Path(os.path.realpath(tempfile.mkdtemp(prefix="forge-canary-")))
    listener = socket.socket()
    try:
        (outside / "canary").write_text("canary")
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.05)
        request = {
            "port": listener.getsockname()[1],
            "outside": str(outside),
            "home": str(Path.home()),
        }
        _held.proof = None
        covered = _shape(profile(Path(_PLACE)), _PLACE)
        probe = ({"canary.csv": b"a\n1\n"}, json.dumps(request), CANARY_SECONDS)
        done = execute(CANARY, *probe, _as=_PROBE)
        seen = _seen(done)
        if seen is None:
            raise Unenforced(
                f"the confined runtime did not start ({done['detail'] or done['status']})"
            )
        reached = True
        try:
            listener.accept()[0].close()
        except OSError:
            reached = False
        refused = {name: seen.get(name) == DENIED for name in REFUSED}
        refused["network"] = refused["network"] and not reached
        refused["write_outside"] = refused["write_outside"] and not (outside / "made").exists()
        allowed = {name: seen.get(name) == "done" for name in ALLOWED}
        hog = execute(HOG, {}, "", CANARY_SECONDS, max_memory=HOG_CEILING, _as=_PROBE)
        # Only the watcher stopping it counts, not any failure that mentions memory.
        refused["memory"] = hog["status"] == "failed" and hog.get("stopped") == "memory"
        baseline: dict[str, bool] = {}
        outside_seen: dict[str, Any] = {}
        if all(refused.values()) and all(allowed.values()):
            # The same attempts, the same launcher, nothing refused: each must work.
            outside_seen = _seen(execute(CANARY, *probe, _as=_BASELINE)) or {}
            baseline = {name: outside_seen.get(name) == "done" for name in REFUSED}
            listener.settimeout(1.0)
            try:
                listener.accept()[0].close()
            except OSError:
                baseline["network"] = False
            baseline["write_outside"] = baseline["write_outside"] and (outside / "made").exists()
            free = execute(HOG, {}, "", CANARY_SECONDS, _as=_BASELINE)
            baseline["memory"] = free["status"] == "done" and "kept" in free["output"]
    finally:
        listener.close()
        shutil.rmtree(outside, ignore_errors=True)
    open_walls = [name for name, held in refused.items() if not held]
    if open_walls:
        raise Unenforced(
            "the cell is not closed: "
            + ", ".join(open_walls).replace("_", " ")
            + " was not refused"
        )
    broken = [name for name, works in allowed.items() if not works]
    if broken:
        raise Unenforced(
            "the cell does not work: " + ", ".join(broken).replace("_", " ") + " failed inside it"
        )
    unproven = [name for name, worked in baseline.items() if not worked]
    if unproven:
        raise Unenforced(
            "the cell cannot be shown to be closed: "
            + ", ".join(unproven).replace("_", " ")
            + " did not work outside the rules either, so its refusal proves nothing"
        )
    # Closed only when the rules are seen to change the answer; otherwise said to be open.
    hidden = (
        seen.get("metadata_outside") == DENIED and outside_seen.get("metadata_outside") == "done"
    )
    _, library = _runtime()
    readable = [str(library), *SYSTEM]
    limits = [
        "files under the interpreter's own library and these system folders can be read: "
        + ", ".join(readable),
        "the probe ran in a disposable folder of its own; the experiment's folder gets the same "
        "rules, compared at its start, and is not probed separately",
        "the memory ceiling is kept by watching a few times a second, not by the system",
    ]
    if not hidden:
        limits.append(
            "file metadata outside the cell (that a file exists, its size and times) can be read"
        )
    _held.proof = (covered, time.monotonic())
    return {
        "method": "sandbox-exec, deny by default",
        "refused": refused,
        "allowed": allowed,
        "baseline": baseline,
        "exposed": {"metadata_outside": not hidden},
        "readable": readable,
        "not_guaranteed": limits,
    }


def run(spec: dict[str, Any], files: dict[str, bytes], time_limit: float) -> dict[str, Any]:
    """One experiment through the interpreter, in the cell. Call ``verify``
    first, every time: a proof of the walls is good for one run. Without one
    the run makes its own, and refuses if it cannot."""
    program = Path(__file__).with_name("machine.py").read_text()
    return execute(program, files, json.dumps(spec), time_limit)
