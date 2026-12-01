"""End to end, through the CLI: a sample project in a temporary directory runs
an epic (planned into a trivial piece and a standard piece) and a standard bead
through plan -> code -> review -> judge -> merge, on fake engines.

The same scenario runs twice: on the fake ``bd`` (fast) and on the real ``bd``
(marked ``realbd``; it proves the whole flow against the real tracker).
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from forge import config as config_mod
from forge.api import Project
from forge.beads import BdTracker

from conftest import REAL_BD, FakeEngines, git, make_repo, write_script

HANDOFF = ["forge", "handoff", "--summary", "Done as the bead asks."]


class FakeOllama(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the base class's name
        body = {
            "/api/version": {"version": "0.0-fake"},
            "/api/tags": {"models": [{"name": "qwen3.8:27b", "model": "qwen3.8:27b"}]},
        }.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body or {}).encode())

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def ollama() -> str:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


TOML = """
[project]
name = "demo"
bead_prefix = "tst"
human = "sam"
gate = "test ! -f FAIL"
gate_main = false
setup = ""

[ship]
mode = "local"

[slots]
coder = 2

[session]
keep_awake = false
kill_grace = "2s"

[review]
require_repro = "off"
promote_after = 1

[schedule]
balance = false
cross_check = false

[lead]
enabled = false

[sandbox]
env_pass = ["FAKE_*"]

[local]
base_url = "{ollama}"

[dispatch]
wake_check = "1s"

[tests]
first = "off"
tester = []

[spec]
check = "off"

[context]
pack = false
"""


def piece(name: str, text: str | None = None) -> list[dict]:
    body = text if text is not None else name
    cmd = (
        f'printf "%s\\n" "{body}" > {name}.txt && git add -A && '
        f'git commit -q -m "[$FORGE_BEAD] {name}"'
    )
    return [{"say": f"Writing {name}."}, {"run": ["sh", "-c", cmd]}, {"run": HANDOFF}]


def finding(title: str, file: str) -> dict:
    return {
        "file": file,
        "line": 1,
        "severity": "P0",
        "title": title,
        "problem": f"{title}: the output is not what the bead asks for.",
        "evidence": f"cat {file}",
        "spec": "Acceptance 1",
        "kind": "new",
        "refers_to": "",
    }


def review(*items: dict) -> list[dict]:
    return [
        {
            "result": {
                "structured": {
                    "summary": "Reviewed.",
                    "acceptance": [
                        {"criterion": "1", "outcome": "verified", "evidence": "read the file"}
                    ],
                    "findings": list(items),
                }
            }
        }
    ]


def rule(finding_id: str, ruling: str) -> list[dict]:
    return [
        {
            "result": {
                "structured": {
                    "rulings": [
                        {"id": finding_id, "ruling": ruling, "reason": f"because {ruling}"}
                    ],
                    "question": "",
                }
            }
        }
    ]


PLAN = {
    "split": True,
    "reason": "Two files behind one format.",
    "children": [
        {
            "key": "hello",
            "title": "Build hello",
            "description": "Write hello.txt.",
            "acceptance": "1. hello.txt exists",
            "tier": "trivial",
            "gate": "test -f hello.txt",
            "depends_on": [],
        },
        {
            "key": "world",
            "title": "Build world",
            "description": "Write world.txt.",
            "acceptance": "1. world.txt exists",
            "tier": "standard",
            "gate": "test -f world.txt",
            "depends_on": ["hello"],
        },
    ],
    "integration": "world.txt must use the same units as hello.txt",
}

RULES = [
    {
        "match": {"role": "planner"},
        "steps": [
            {
                "commit": {
                    "path": "contract/format.md",
                    "text": "hello then world\n",
                    "message": "[epic] contracts",
                }
            },
            {"result": {"structured": PLAN}},
        ],
    },
    {"match": {"role": "coder", "contains": "Build hello"}, "steps": piece("hello")},
    {"match": {"role": "coder", "contains": "Build world"}, "steps": piece("world")},
    # the standard bead: a first try the reviewer faults, then the fix
    {
        "match": {"role": "coder", "contains": "Add a farewell", "n": 1},
        "steps": piece("farewell", "bye"),
    },
    {
        "match": {"role": "coder", "contains": "Add a farewell"},
        "steps": piece("farewell", "goodbye"),
    },
    {
        "match": {"role": "reviewer", "contains": "Add a farewell", "n": 1},
        "steps": review(finding("Too curt", "farewell.txt")),
    },
    {"match": {"role": "reviewer", "contains": "Add a farewell"}, "steps": review()},
    {"match": {"role": "judge", "contains": "Too curt"}, "steps": rule("r1-1", "blocks")},
    # the epic's integration review: one finding the judge does not let block
    {
        "match": {"role": "reviewer", "contains": "integration review"},
        "steps": review(finding("Units differ on a 21x16 panel", "world.txt")),
    },
    {"match": {"role": "judge", "contains": "Units differ"}, "steps": rule("r1-1", "not_blocking")},
]


def forge(repo: Path, env: dict[str, str], *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "forge", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"forge {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout + proc.stderr


@pytest.mark.parametrize(
    "tracker_kind", ["fakebd", pytest.param("realbd", marks=pytest.mark.realbd)]
)
def test_plan_code_review_judge_merge(
    tracker_kind: str, tmp_path: Path, fake_bin: Path, engines: FakeEngines, ollama: str
) -> None:
    repo = make_repo(tmp_path / "demo", TOML.format(ollama=ollama))
    if tracker_kind == "realbd":
        if not REAL_BD:
            pytest.skip("bd is not installed")
        (fake_bin / "bd").unlink()  # the engines fixture put the fake one there
        subprocess.run(
            [REAL_BD, "init", "--prefix", "tst"], cwd=repo, check=True, capture_output=True
        )
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "bd init")
        bd = REAL_BD
    else:
        bd = str(fake_bin / "bd")
    cfg = config_mod.load(repo / "forge.toml")
    project = Project.for_config(cfg, tracker=BdTracker(repo, bd=bd, backoff=0.5))
    env = {**os.environ, "FORGE_BD_BACKOFF": "0.5"}
    engines.plan(*RULES)

    epic = project.tracker.create(
        "Greeting tool",
        issue_type="epic",
        description="Say hello and world.",
        acceptance="1. both files exist",
        priority=1,
    )
    solo = project.tracker.create(
        "Add a farewell",
        description="Write farewell.txt.",
        acceptance="1. says goodbye",
        assignee="Ralph",
        labels=["tier:standard"],
        priority=2,
    )

    # ---- pass 1: the plan is made; the standard bead goes all the way ----------
    assert "queued for planning" in forge(repo, env, "plan", epic.id)
    log = forge(repo, env, "run", "--once")
    got = project.tracker.show(solo.id)
    assert (got.loop, got.status, got.assignee) == ("accept", "closed", "sam"), log
    assert (repo / "farewell.txt").read_text() == "goodbye\n"
    assert got.round == 2 and got.tier == "hard"  # one failed round, so one promotion
    for marker in (
        "Claimed for Ralph",
        "Handed off by Ralph for review round 1.",
        "Review round 1 started",
        "Returned to Ralph after review round 1. 1 blocking findings: r1-1 [P0] farewell.txt:1",
        "Promoted from tier standard to hard: review round 1 failed",
        "Review round 2 passed. No findings.",
        "Merged into main.",
    ):
        assert marker in got.notes, marker
    assert got.notes.count("Session cost:") == 5  # coder, reviewer, judge, coder, reviewer
    planned = project.tracker.show(epic.id)
    assert (planned.loop, planned.assignee) == ("plan-review", "sam"), log
    shown = forge(repo, env, "plan", "show", epic.id)
    assert "Splits into 2 pieces." in shown and "- world [standard] (after hello)" in shown

    # ---- pass 2: the human approves; pieces, integration review, merge ----------
    assert "plan approved" in forge(repo, env, "plan", "approve", epic.id)
    log = forge(repo, env, "run", "--once")
    done = project.tracker.show(epic.id)
    assert (done.loop, done.status, done.assignee) == ("accept", "closed", "sam"), log
    for name in ("hello", "world"):
        assert (repo / f"{name}.txt").read_text() == f"{name}\n"
    assert (repo / "contract" / "format.md").exists()
    assert git(repo, "status", "--porcelain", "--untracked-files=no") == ""
    assert "The judge ruled no finding blocking (1 non-blocking)." in done.notes
    kids = project.tracker.list(statuses=("closed",), parent=epic.id)
    kids = [k for k in kids if "forge:planned" in k.labels]
    assert sorted(k.title for k in kids) == ["Build hello", "Build world"]
    assert all(k.loop == "done" for k in kids)

    # ---- what was recorded ----------------------------------------------------------
    sessions = list(project.store.sessions())
    by_bead: dict[str, list[dict]] = {}
    for row in sessions:
        by_bead.setdefault(row["bead"], []).append(row)
    hello = next(k for k in kids if k.title == "Build hello")
    world = next(k for k in kids if k.title == "Build world")
    assert [(s["role"], s["engine"]) for s in by_bead[hello.id]] == [("coder", "claude-local")]
    assert by_bead[hello.id][0]["cost_kind"] == "local"  # the trivial piece ran on the PC
    assert [(s["role"], s["model"]) for s in by_bead[world.id]] == [("coder", "claude-sonnet-5-5")]
    assert [s["role"] for s in by_bead[epic.id]] == ["planner", "reviewer", "judge"]
    assert [s["role"] for s in by_bead[solo.id]] == [
        "coder",
        "reviewer",
        "judge",
        "coder",
        "reviewer",
    ]
    assert all(s["outcome"] == "ok" for s in sessions)
    kinds = {e["type"] for e in project.store.events()}
    assert {
        "session_started",
        "session_ended",
        "tool_call",
        "message",
        "state_changed",
        "finding",
        "ruling",
        "promotion",
        "merge",
        "gate",
    } <= kinds
    assert not [e for e in project.store.events() if e["type"] == "rate_limit"]
    # the non-blocking finding waits for the human, and becomes a bead in one step
    listed = json.loads(forge(repo, env, "findings", "list", epic.id, "--json"))
    assert [f["title"] for f in listed["findings"]] == ["Units differ on a 21x16 panel"]
    made = json.loads(forge(repo, env, "followup", epic.id, "r1-1", "--json"))
    follow = project.tracker.show(made["created"])
    assert follow.title == "Units differ on a 21x16 panel" and follow.assignee == ""
    assert "is done" in forge(repo, env, "done", epic.id)
    status = json.loads(forge(repo, env, "status", "--json"))
    waiting = {row["id"]: row["waiting_on"] for row in status["beads"]}
    assert waiting == {follow.id: "refine"}  # nothing else is open
    assert write_script  # (imported for parity with the other test modules)
