"""The FreeHand coder. No model calls, including in the macOS sandbox test."""

import json
import sys

import pytest
from test_dispatcher import code, harness_with, review_with

from forge import config, engines, routes, stats
from forge.engines.base import Launch, SessionSpec
from forge.events import Totals
from forge.ratelimit import provider_of

ROUTE = """
[routing.standard.coder]
engine = "freehand"
model = "pilot"
effort = "low"
"""
UNPRICED = (
    ROUTE
    + """
[budget.coder]
max_turns = 5
max_usd = 0
"""
)


def test_opt_in_coder_only(tmp_path):
    assert routes.parse_spec("freehand-low", "coder").engine == "freehand"
    assert provider_of("freehand") == "codex"
    with pytest.raises(routes.RouteError, match="coder"):
        routes.parse_spec("freehand:gpt", "judge")
    with pytest.raises(config.ConfigError, match="coder"):
        config.from_dict({"routing": {"standard": {"reviewer": {"engine": "freehand"}}}}, tmp_path)


def test_pricing_and_usage(tmp_path):
    engine = engines.get("freehand")
    route = config.Route("freehand", "pilot", "low")
    base = {"project": {"human": "sam", "bead_prefix": "tst"}, "ship": {"mode": "local"}}
    cfg = config.from_dict(base, tmp_path)
    assert "price" in engine.preflight(cfg, route)
    totals = Totals()
    for obj in [
        {
            "type": "model_call",
            "input_tokens": 90,
            "cached_tokens": 60,
            "output_tokens": 21,
            "reasoning_tokens": 11,
        },
        {"type": "model_call", "input_tokens": 50, "cached_tokens": 40, "output_tokens": 9},
        {"type": "result", "status": "stopped_max_cost"},
    ]:
        for e in engine.parse(obj):
            totals.add(e)
    assert totals.sent["input"] == 40 and totals.sent["cache_read"] == 100
    assert (totals.output_tokens, totals.thinking_tokens, totals.turns) == (30, 11, 2)
    assert totals.is_error and totals.subtype == "error_max_budget_usd"
    assert engine.cost(totals, route, cfg) == (None, "unknown")
    prices = tmp_path / "prices.json"
    prices.write_text(json.dumps({"pilot": {"input": 2, "cached_input": 1, "output": 4}}))
    cfg = config.from_dict({**base, "paths": {"prices": str(prices)}}, tmp_path)
    assert engine.cost(totals, route, cfg) == (pytest.approx(300 / 1e6), "estimated")
    spec = SessionSpec(
        "s", "coder", "b", "fix", route, tmp_path / "tree", cfg, tmp_path / "private", 5, 0.25
    )
    spec.cwd.mkdir()
    launch = engine.launch(spec)
    assert "--offline" in launch.argv and "-I" in launch.argv
    data = json.loads((spec.work_dir / "config.json").read_text())
    assert (data["max_turns"], data["max_cost_usd"]) == (5, 0.25)
    assert data["pricing_per_token"]["input"] == 2 / 1e6
    assert data["auth"] == "chatgpt" and not data["project_instructions"]


@pytest.mark.parametrize(
    "status,subtype",
    [("stopped_max_turns", "error_max_turns"), ("stopped_usage_limit", "stopped_usage_limit")],
)
def test_limits(status, subtype):
    t = Totals()
    for event in engines.get("freehand").parse({"type": "result", "status": status}):
        t.add(event)
    assert t.is_error and t.subtype == subtype
    if "usage" in status:
        assert t.rate and t.rate.rejected


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt")
def test_shell_is_confined(tmp_path, monkeypatch):
    from forge.engines._freehand_worker import shell

    tree = tmp_path / "tree with spaces"
    tree.mkdir()
    secret = tmp_path / "outside"
    secret.write_text("hidden")
    (tree / "link").symlink_to(secret)
    (tree / ".git").write_text("protected")
    monkeypatch.setenv("FAKE_SECRET", "hidden")

    def run(command):
        return shell(tree, tmp_path / "scratch", command)

    assert "worked" in run("echo worked > file && cat file")
    assert (tree / "file").read_text().strip() == "worked"
    assert "hidden" not in run('echo "$FAKE_SECRET"; cat link')
    run("echo broken > link; echo broken > .git; touch ../escape")
    assert not (tmp_path / "escape").exists()
    assert secret.read_text() == "hidden" and (tree / ".git").read_text() == "protected"
    assert "permitted" in run("/usr/bin/curl -v --max-time 1 http://127.0.0.1:1").lower()


@pytest.mark.parametrize("target", ["codex", "claude"])
def test_unavailable_falls_back(repo, engines, monkeypatch, target):
    h = harness_with(
        repo,
        engines,
        UNPRICED + '\n[engines.freehand]\nbin="missing-uvx"\n'
        f'[rate_limits.fallback]\ncoder=[{{engine="{target}"}}]\n',
    )
    h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    row = h.sessions()[0]
    assert (row["engine"], row["route_source"]) == (target, "fallback")


def test_budget_without_price_never_silently_reroutes(repo, engines):
    h = harness_with(repo, engines, ROUTE)
    h.bead()
    h.run(max_sessions=1)
    assert not h.sessions() and "price" in h.log()


def test_handoff_and_review(repo, engines, monkeypatch):
    from forge.engines.freehand import FreeHandEngine

    h = harness_with(repo, engines, UNPRICED)
    bead = h.bead()
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")

    def launch(self, spec):
        summary = "FORGE_HANDOFF " + json.dumps(
            {"summary": "Adds greeting", "files": ["hello.txt"]}
        )
        return Launch(
            [
                sys.executable,
                "-c",
                "open('hello.txt','w').write('hello');print("
                + repr(json.dumps({"type": "result", "status": "done", "summary": summary}))
                + ")",
            ]
        )

    monkeypatch.setattr(FreeHandEngine, "launch", launch)
    engines.plan({"match": {"role": "reviewer"}, "steps": review_with()})
    h.run(max_sessions=2)
    assert h.show(bead.id).loop == "merge-wait", h.log()
    data = stats.compute(h.sessions(), h.events("state_changed"))["by_coder_engine"]["freehand"]
    assert (data["sessions"], data["passed"], data["returned"]) == (1, 1, 0)
    assert data["wall_seconds"] == h.sessions()[0]["wall_seconds"]


def test_cap_is_least_remaining(repo, engines, monkeypatch):
    from forge import spend
    from forge.engines.freehand import FreeHandEngine

    h = harness_with(
        repo, engines, ROUTE + "\n[spend]\nper_bead_usd=9\ncodex_day_usd=4\nper_day_usd=8\n"
    )
    bead = h.bead()
    d = h.dispatcher()
    d.ledger.append(project=spend.project_key(d.cfg), bead=bead.id, provider="codex", cost_usd=3.75)
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")
    seen = []

    def launch(self, spec):
        seen.append(spec.max_usd)
        return Launch(["/usr/bin/false"])

    monkeypatch.setattr(FreeHandEngine, "launch", launch)
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    d.run(once=True, max_sessions=2)
    assert seen == [0.25]
    assert [s["engine"] for s in h.sessions()] == ["freehand", "claude"]


def test_commit_does_not_stage_extra_files(repo):
    from forge import gitops
    from forge.engines.freehand import commit

    (repo / "private").write_text("leave this alone")
    (repo / "target").write_text("work")
    for path in (".", "../outside", "/tmp", ".git/config", ".env"):
        with pytest.raises(ValueError):
            commit(repo, json.dumps({"summary": "bad", "files": [path]}))
    commit(repo, json.dumps({"summary": "add feature", "files": ["target"]}))
    assert gitops.out(repo, "show", "--format=", "--name-only", "HEAD") == "target"


def test_review_matches_handoff_session():
    sessions = [
        {"role": "coder", "session": "a", "engine": "freehand", "bead": "x", "input_tokens": 35},
        {"role": "coder", "session": "b", "engine": "codex", "bead": "x"},
    ]
    events = [
        {"type": "state_changed", "bead": "x", "action": action, "session": s}
        for action, s in [
            ("handoff", "a"),
            ("return", "review"),
            ("handoff", "b"),
            ("pass", "judge"),
        ]
    ]
    data = stats.compute(sessions, events)["by_coder_engine"]
    assert data["freehand"]["input_tokens"] == 35 and data["freehand"]["returned"] == 1
    assert data["freehand"]["passed"] == 0 and data["codex"]["passed"] == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt")
def test_handoff_gate_is_confined(repo, engines, monkeypatch):
    from forge.engines.freehand import FreeHandEngine

    outside = repo.parent / "gate-escape"
    h = harness_with(repo, engines, UNPRICED, replace=("test ! -f FAIL", "bash check.sh"))
    bead = h.bead()
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")

    def launch(self, spec):
        (spec.cwd / "check.sh").write_text(f'touch "{outside}" 2>/dev/null && exit 1\nexit 0\n')
        summary = "FORGE_HANDOFF " + json.dumps({"summary": "check", "files": ["check.sh"]})
        return Launch(
            ["/bin/echo", json.dumps({"type": "result", "status": "done", "summary": summary})]
        )

    monkeypatch.setattr(FreeHandEngine, "launch", launch)
    h.run(max_sessions=1)
    assert not outside.exists()
    assert h.show(bead.id).loop == "review", h.log()
    from forge import mergequeue

    engines.plan({"match": {"role": "reviewer"}, "steps": review_with()})
    h.run(max_sessions=1)
    merged = mergequeue.merge_one(h.project, h.show(bead.id))
    assert not outside.exists()
    assert merged.status == "merged"


def test_unsafe_alternate_is_skipped(repo, engines):
    h = harness_with(
        repo,
        engines,
        UNPRICED + '\n[engines.freehand]\nbin="missing-uvx"\n[engines.codex]\nsandbox="off"\n',
    )
    h.bead()
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=1)
    assert h.sessions()[0]["engine"] == "claude"


def test_rebase_uses_git_capable_coder(repo, engines, monkeypatch):
    from forge import actions
    from forge.engines.freehand import FreeHandEngine

    h = harness_with(repo, engines, UNPRICED)
    bead = h.bead()
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "FreeHand unavailable: test")
    engines.plan(
        {"match": {"role": "coder"}, "steps": code()},
        {"match": {"role": "reviewer"}, "steps": review_with()},
    )
    h.run(max_sessions=2)
    actions.transition(h.project, h.show(bead.id), "need-rebase", "forge", reason="test")
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")
    monkeypatch.setattr(FreeHandEngine, "launch", lambda *_: Launch(["/usr/bin/false"]))
    engines.plan({"match": {"role": "coder"}, "steps": [{"run": ["forge", "handoff"]}]})
    h.run(max_sessions=1)
    assert h.sessions()[-1]["engine"] == "codex"


def test_worker_stops_before_tools_on_budget(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    from forge.engines import _freehand_worker as worker

    (tmp_path / "config.json").write_text(
        json.dumps({"max_cost_usd": 0.01, "workdir": str(tmp_path), "model": "pilot"})
    )

    class Fake:
        meta = {"session_id": "mock", "cost_usd": 0.15}

        def journal(self, kind, **fields):
            pass

        def run(self):
            self.journal("model_call", cost_usd=0.15)
            pytest.fail("worker continued after exceeding budget")

    monkeypatch.setattr(
        worker.importlib, "import_module", lambda name: SimpleNamespace(Agent=lambda _: Fake())
    )
    assert worker.main(tmp_path) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events[-2]["cost_usd"] == 0.15
    assert events[-1]["status"] == "stopped_max_cost"


@pytest.mark.parametrize(
    ("limit", "problem"),
    [
        ("codex_day_usd", ""),
        ("per_day_usd", "FreeHand unavailable: test"),
        ("claude_day_usd", "FreeHand unavailable: test"),
    ],
)
def test_concurrent_coders_do_not_allocate_same_daily_budget(
    repo, engines, monkeypatch, limit, problem
):
    from forge.engines.freehand import FreeHandEngine

    h = harness_with(repo, engines, ROUTE + f"\n[spend]\n{limit}=1\n")
    h.bead()
    h.bead("second")
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: problem)
    d = h.dispatcher()
    seen = []

    def start(job):
        d.running[job.slot] = job
        seen.append(job.remaining_usd)
        return True

    monkeypatch.setattr(d, "start", start)
    d.tick()
    assert seen == [1.0]


def test_start_failure_can_fall_back_even_with_one_crash_limit(repo, engines, monkeypatch):
    from forge.engines.freehand import FreeHandEngine

    h = harness_with(repo, engines, UNPRICED, ("[session]", "[session]\nmax_failures=1"))
    h.bead()
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")
    monkeypatch.setattr(FreeHandEngine, "launch", lambda *_: Launch(["/usr/bin/false"]))
    engines.plan({"match": {"role": "coder"}, "steps": code()})
    h.run(max_sessions=2)
    assert [r["engine"] for r in h.sessions()] == ["freehand", "codex"]


def test_over_budget_done_does_not_commit(repo, engines, monkeypatch):
    from forge.engines.freehand import FreeHandEngine

    h = harness_with(repo, engines, ROUTE + "\n[budget.coder]\nmax_usd=0.01\n")
    bead = h.bead()
    monkeypatch.setattr(FreeHandEngine, "preflight", lambda *_: "")
    monkeypatch.setattr(FreeHandEngine, "cost", lambda *_: (0.5, "estimated"))

    def launch(self, spec):
        (spec.cwd / "hello.txt").write_text("hello")
        summary = "FORGE_HANDOFF " + json.dumps(dict(summary="ok", files=["hello.txt"]))
        data = json.dumps(dict(type="result", status="done", summary=summary))
        return Launch(["/bin/echo", data])

    monkeypatch.setattr(FreeHandEngine, "launch", launch)
    h.run(max_sessions=1)
    assert h.show(bead.id).loop != "review"
    assert h.sessions()[0]["outcome"] == "budget"


def test_limit_detour_skips_disabled_sandboxes(repo, engines):
    from forge.ratelimit import Limit

    h = harness_with(
        repo,
        engines,
        UNPRICED
        + """
[engines.claude]
sandbox="off"
[rate_limits]
on_limit="fallback"
[rate_limits.fallback]
coder=[{engine="claude"}]
""",
    )
    d = h.dispatcher()
    d.limits.mark("codex", Limit(d.clock() + 300, "five_hour", "test"))
    assert d.router.choose("coder").route is None
