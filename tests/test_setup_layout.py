from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import fakeherdr
import pytest

from forge import config as config_mod
from forge.config import Config
from forge.setup import layout

from conftest import write_script


@pytest.fixture
def herdr(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "herdr"
    root.mkdir()
    monkeypatch.setenv("FAKE_HERDR_DIR", str(root))
    monkeypatch.setenv("FORGE_HERDR_DOCS", str(root / "docs.json"))
    write_script(
        fake_bin / "herdr-app", "import fakeherdr\nsys.exit(fakeherdr.main(sys.argv[1:]))\n"
    )
    return root


def do_calls(herdr: Path) -> list[dict]:
    return fakeherdr.calls(herdr)


def state(herdr: Path) -> dict:
    return json.loads((herdr / "state.json").read_text())


def names(herdr: Path) -> list[str]:
    return sorted(
        t["name"] for s in state(herdr)["spaces"] for tab in s["tabs"] for t in tab["terminals"]
    )


ALL = [
    "forge-agent-coder-1:demo",
    "forge-agent-coder-2:demo",
    "forge-agent-judge:demo",
    "forge-agent-lead:demo",
    "forge-agent-review:demo",
    "forge-agent-tester:demo",
    "forge-board:demo",
    "forge-lead:demo",
    "forge-run:demo",
]


def panes_of(herdr: Path, tab_name: str) -> list[str]:
    (tab,) = [t for t in state(herdr)["spaces"][0]["tabs"] if t["name"] == tab_name]
    return [t["name"] for t in tab["terminals"]]


def test_an_empty_desktop_gets_the_full_layout(cfg: Config, herdr: Path) -> None:
    result = layout.layout(cfg)
    assert result.ok, result.message
    assert names(herdr) == ALL
    st = state(herdr)
    assert [s["name"] for s in st["spaces"]] == ["demo"]
    # three tabs, so that each view has room: the project's status with the lead
    # (its decisions, and its own seat under them: it is idle most of the time),
    # the working agents, and forge run itself
    assert [t["name"] for t in st["spaces"][0]["tabs"]] == ["status", "agents", "run"]
    assert panes_of(herdr, "status") == [
        "forge-board:demo",
        "forge-lead:demo",
        "forge-agent-lead:demo",
        "forge-agent-judge:demo",
    ]
    assert sorted(panes_of(herdr, "agents")) == [
        "forge-agent-coder-1:demo",
        "forge-agent-coder-2:demo",
        "forge-agent-review:demo",
        "forge-agent-tester:demo",
    ]
    assert panes_of(herdr, "run") == ["forge-run:demo"]
    # the later tabs went into the space the first step made
    tab_new = [c for c in do_calls(herdr) if c["command"] == "tab.new"]
    assert [c["args"]["space"] for c in tab_new] == [st["spaces"][0]["id"]] * 2
    assert len(result.data["steps"]) == len(do_calls(herdr))
    assert all(step["ok"] for step in result.data["steps"])


def test_a_second_run_makes_no_do_calls(cfg: Config, herdr: Path) -> None:
    layout.layout(cfg)
    before = len(do_calls(herdr))
    again = layout.layout(cfg)
    assert again.ok and "Nothing to do" in again.message
    assert len(do_calls(herdr)) == before


def test_a_closed_pane_is_the_only_one_recreated(cfg: Config, herdr: Path) -> None:
    layout.layout(cfg)
    st = state(herdr)
    tab = st["spaces"][0]["tabs"][0]
    tab["terminals"] = [t for t in tab["terminals"] if t["name"] != "forge-lead:demo"]
    (herdr / "state.json").write_text(json.dumps(st))
    (herdr / "calls.jsonl").unlink()
    result = layout.layout(cfg)
    assert result.ok
    calls = do_calls(herdr)
    assert [c["command"] for c in calls] == ["pane.split", "pane.rename"]
    assert calls[1]["args"]["name"] == "forge-lead:demo"
    assert calls[0]["args"]["argv"][:3] == ["forge", "decisions", "--watch"]
    assert len(names(herdr)) == 9


def test_an_ended_pane_is_restarted_only_with_restart(cfg: Config, herdr: Path) -> None:
    layout.layout(cfg)
    st = state(herdr)
    old = next(
        t for t in st["spaces"][0]["tabs"][0]["terminals"] if t["name"] == "forge-board:demo"
    )
    old["status"] = "exited"
    (herdr / "state.json").write_text(json.dumps(st))
    (herdr / "calls.jsonl").unlink()
    plain = layout.layout(cfg)
    assert plain.ok and "--restart" in plain.message
    assert do_calls(herdr) == []
    import fcntl

    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with (cfg.state_dir / "run.lock").open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)  # forge run is running: only the ended pane changes
        restarted = layout.layout(cfg, restart=True)
    assert restarted.ok
    assert [c["command"] for c in do_calls(herdr)] == ["pane.split", "pane.close", "pane.rename"]
    assert names(herdr).count("forge-board:demo") == 1
    assert len(names(herdr)) == 9


def test_dry_run_runs_nothing(cfg: Config, herdr: Path) -> None:
    result = layout.layout(cfg, dry_run=True)
    assert result.ok and "nothing was run" in result.message
    assert do_calls(herdr) == []
    assert not (herdr / "state.json").exists()
    assert len(result.data["planned"]) == 18  # space.new, 2 tab.new, 6 splits, 9 renames


def test_without_herdr_app_the_command_fails_clearly(
    cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    result = layout.layout(cfg)
    assert not result.ok
    assert "herdr-app is not installed" in result.message


def test_the_space_and_the_first_pane_start_in_the_primary_checkout(
    cfg: Config, herdr: Path
) -> None:
    layout.layout(cfg)
    first = do_calls(herdr)[0]
    assert first["command"] == "space.new"
    assert first["args"]["folder"] == str(cfg.primary)
    assert first["args"]["focus"] is False
    for call in do_calls(herdr):
        if "argv" in call["args"]:
            argv = call["args"]["argv"]
            assert argv[argv.index("--project") + 1] == str(cfg.primary)


def test_direnv_is_used_only_when_envrc_exists(cfg: Config, herdr: Path) -> None:
    plain = layout.pane_argv(cfg, "run")
    assert plain[0] == "forge"
    (cfg.primary / ".envrc").write_text("export X=1\n")
    wrapped = layout.pane_argv(cfg, "board")
    assert wrapped[:3] == ["direnv", "exec", str(cfg.primary)]
    assert wrapped[3:6] == ["forge", "board", "--watch"]
    assert layout.pane_argv(cfg, "agent-coder-2")[3:7] == ["forge", "agent", "coder-2", "--watch"]


def test_names_with_spaces_and_quotes_are_passed_as_json(repo: Path, herdr: Path) -> None:
    text = (repo / "forge.toml").read_text().replace('name = "demo"', "name = \"my 'app' x\"")
    (repo / "forge.toml").write_text(text)
    cfg = config_mod.load(repo / "forge.toml")
    result = layout.layout(cfg, space='Team "A" & co')
    assert result.ok, result.message
    spaces = state(herdr)["spaces"]
    assert spaces[0]["name"] == 'Team "A" & co'
    assert "forge-run:my 'app' x" in names(herdr)
    # The arguments reached herdr-app as one JSON object each, unchanged.
    assert do_calls(herdr)[0]["args"]["name"] == 'Team "A" & co'


def test_an_existing_space_without_the_tab_gets_a_new_tab(cfg: Config, herdr: Path) -> None:
    (herdr / "state.json").write_text(
        json.dumps(
            {
                "n": 10,
                "spaces": [
                    {
                        "id": "sp1",
                        "name": "demo",
                        "folder": "/x",
                        "tabs": [{"id": "tb1", "name": "1", "terminals": []}],
                    }
                ],
            }
        )
    )
    result = layout.layout(cfg)
    assert result.ok, result.message
    commands = [c["command"] for c in do_calls(herdr)]
    assert commands[0] == "tab.new" and "space.new" not in commands
    assert do_calls(herdr)[0]["args"]["space"] == "sp1"
    assert len(state(herdr)["spaces"]) == 1


def test_a_refused_command_stops_and_reports_the_step(cfg: Config, herdr: Path) -> None:
    def run(command: str, args: dict) -> dict:
        raise layout.HerdrError("no such pane")

    result = layout.layout(cfg, ls=lambda: [], run=run)
    assert not result.ok
    assert "space.new" in result.message
    assert result.data["steps"][0]["ok"] is False


def test_a_run_started_elsewhere_gets_no_second_run_pane(cfg: Config) -> None:
    # Found on the first real use: forge run was already going (started outside
    # Herdr), and the layout would have started a second one in a pane, which
    # exits at once because the project is taken.
    steps, notes = layout.plan_with_notes(cfg, [], run_held=True)
    started = [s.args["argv"][:3] for s in steps if "argv" in s.args]
    assert ["forge", "run", "--project"] not in started
    assert started[:2] == [["forge", "board", "--watch"], ["forge", "decisions", "--watch"]]
    renamed = [s.args["name"] for s in steps if s.command == "pane.rename"]
    assert "forge-run:demo" not in renamed and len(renamed) == 8
    assert not any(s.args.get("name") == "run" for s in steps)  # and no empty run tab
    assert any("forge run is already going" in note for note in notes), notes
    # with no run going (or unknown), forge run gets its own tab
    for held in (False, None):
        made = layout.plan_with_notes(cfg, [], run_held=held)[0]
        run = next(s for s in made if s.save == "run")
        assert run.command == "tab.new" and run.args["name"] == "run"
        assert run.args["argv"][:2] == ["forge", "run"]


def test_plan_is_pure_and_names_each_pane(cfg: Config) -> None:
    steps = layout.plan(cfg, [])
    renamed = [s.args["name"] for s in steps if s.command == "pane.rename"]
    assert renamed == [
        "forge-board:demo",
        "forge-lead:demo",
        "forge-agent-lead:demo",
        "forge-agent-judge:demo",
        "forge-agent-coder-1:demo",
        "forge-agent-coder-2:demo",
        "forge-agent-review:demo",
        "forge-agent-tester:demo",
        "forge-run:demo",
    ]
    assert os.environ.get("FAKE_HERDR_DIR") is None
    # status tab: the board; to its right the lead's decisions, the lead's seat under them
    opened = {
        s.args.get("tab") or s.args.get("name"): s
        for s in steps
        if "tab" in s.command or s.command == "space.new"
    }
    assert opened["status"].command == "space.new" and opened["agents"].command == "tab.new"
    assert opened["agents"].args["space"] == "@space"  # looked up once the space exists
    assert opened["run"].command == "tab.new" and opened["run"].args["argv"][:2] == ["forge", "run"]
    splits = {s.save: s.args for s in steps if s.command == "pane.split"}
    assert (splits["lead"]["pane"], splits["lead"]["direction"]) == ("@board", "right")
    assert splits["lead"]["argv"][:3] == ["forge", "decisions", "--watch"]
    assert (splits["agent-lead"]["pane"], splits["agent-lead"]["direction"]) == ("@lead", "down")
    assert splits["agent-lead"]["argv"][:4] == ["forge", "agent", "lead", "--watch"]
    # agents tab: the coders side by side, the reviewer and the tester under them
    assert (splits["agent-coder-2"]["pane"], splits["agent-coder-2"]["direction"]) == (
        "@agent-coder-1",
        "right",
    )
    assert (splits["agent-review"]["pane"], splits["agent-review"]["direction"]) == (
        "@agent-coder-1",
        "down",
    )
    assert (splits["agent-tester"]["pane"], splits["agent-tester"]["direction"]) == (
        "@agent-coder-2",
        "down",
    )
    assert splits["agent-tester"]["argv"][:4] == ["forge", "agent", "tester", "--watch"]


def test_the_earlier_layout_is_left_alone_and_named(cfg: Config) -> None:
    old = layout.Space(
        "sp1",
        "demo",
        (
            layout.Tab(
                "tb1",
                "forge",
                (
                    layout.Pane("p1", "t1", "forge-watch:demo", "idle"),
                    layout.Pane("p2", "t2", "forge-queue:demo", "idle"),
                    layout.Pane("p3", "t3", "forge-lead:demo", "idle"),
                ),
            ),
        ),
    )
    steps, notes = layout.plan_with_notes(cfg, [old], run_held=True)
    assert not any(s.command in ("pane.close", "tab.close") for s in steps)
    assert any("from the earlier layout" in note for note in notes)
    assert any("forge-lead:demo: already running, left alone" in note for note in notes)
    assert [s.args["name"] for s in steps if s.command == "tab.new"] == ["status", "agents"]


def test_pane_names_come_from_the_saved_layout_not_the_listing(cfg: Config, herdr: Path) -> None:
    """The real `herdr-app ls` shows `"name": null` for a renamed pane; without
    the saved layout a second run would build every pane again."""
    layout.layout(cfg)
    listed = json.loads(
        subprocess.run(["herdr-app", "ls"], capture_output=True, text=True, check=True).stdout
    )
    terminals = [t for s in listed["spaces"] for tab in s["tabs"] for t in tab["terminals"]]
    assert len(terminals) == 9 and all(t["name"] is None for t in terminals)
    found = [p.name for s in layout.read_layout() for tab in s.tabs for p in tab.panes]
    assert sorted(found) == ALL
    # with the saved layout gone the names are unknown: say so instead of guessing
    (herdr / "docs.json").unlink()
    blind = layout.layout(cfg, dry_run=True)
    assert "pane names" in blind.message and "Would run" in blind.message


def test_titles_are_read_from_the_shape_the_real_file_has() -> None:
    blocks = [
        {
            "type": "block",
            "id": "p532a",
            "size": 0.5,
            "title": "Ralph watcher",
            "content": {"terminal": "t3c"},
        },
        {"type": "block", "id": "p6b15", "content": {"terminal": "t9"}},
        {"type": "block", "id": "pa494", "title": "Guide", "content": {"mod": "course"}},
    ]
    tab = {"name": "control", "root": {"type": "split", "children": blocks}}
    doc = {"herdr-app": {"spaces": [{"name": "sandbox", "tabs": [tab]}]}}
    assert layout.parse_titles(doc) == {"p532a": "Ralph watcher", "pa494": "Guide"}
    assert layout.parse_titles("not a layout") == {}


def test_the_first_pane_of_a_new_space_is_found_through_its_terminal(
    cfg: Config, herdr: Path
) -> None:
    """`space.new` and `tab.new` answer with a terminal, not a pane."""
    result = layout.layout(cfg)
    first = result.data["steps"][0]
    assert first["command"] == "space.new" and "pane" not in first["reply"]
    assert first["reply"]["terminal"]
    renames = [c for c in do_calls(herdr) if c["command"] == "pane.rename"]
    assert all(c["args"]["pane"].startswith("p") for c in renames) and len(renames) == 9


def test_a_run_pane_without_a_running_forge_is_reported_and_restarted(
    cfg: Config, herdr: Path
) -> None:
    layout.layout(cfg)
    # Nothing holds the project's lock: the pane is there, forge run is not.
    again = layout.layout(cfg)
    assert again.ok and not again.data["steps"]
    assert "no forge run holds this project" in again.message
    before = len(do_calls(herdr))
    restarted = layout.layout(cfg, restart=True)
    assert restarted.ok
    new = [c["command"] for c in do_calls(herdr)[before:]]
    assert new == ["pane.split", "pane.close", "pane.rename"]
    assert names(herdr) == ALL


def test_a_run_pane_is_left_alone_while_forge_run_holds_the_project(
    cfg: Config, herdr: Path
) -> None:
    import fcntl

    layout.layout(cfg)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with (cfg.state_dir / "run.lock").open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        before = len(do_calls(herdr))
        result = layout.layout(cfg, restart=True)
        assert result.ok and "Nothing to do" in result.message
        assert "no forge run holds" not in result.message
        assert len(do_calls(herdr)) == before


# ---- found by an independent review of the two-tab layout (2026-11-30) ----


def earlier_layout() -> dict:
    """The space the previous `forge layout` made: one tab `forge`, four panes."""
    kinds = ("run", "watch", "queue", "lead")
    return {
        "n": 20,
        "spaces": [
            {
                "id": "sp1",
                "name": "demo",
                "folder": "/x",
                "tabs": [
                    {
                        "id": "tb1",
                        "name": "forge",
                        "terminals": [
                            {
                                "terminal": f"t{i}",
                                "pane": f"p{i}",
                                "status": "idle",
                                "app": None,
                                "name": f"forge-{kind}:demo",
                                "argv": [],
                                "folder": "/x",
                                "sub_agents": [],
                            }
                            for i, kind in enumerate(kinds, 1)
                        ],
                    }
                ],
            }
        ],
    }


def tabs(herdr: Path) -> dict[str, list[str]]:
    return {
        t["name"]: [x["name"] for x in t["terminals"]] for t in state(herdr)["spaces"][0]["tabs"]
    }


def test_the_advice_to_close_the_old_tab_names_what_still_runs_in_it(
    cfg: Config, herdr: Path
) -> None:
    fakeherdr.save(earlier_layout())
    steps, notes = layout.plan_with_notes(cfg, layout.read_layout(), run_held=True)
    # forge run goes in the old tab's run pane, and the layout keeps using it
    assert any("forge-run:demo: already running, left alone" in n for n in notes), notes
    assert not any(s.save == "run" for s in steps)
    (advice,) = [n for n in notes if "close it" in n]
    assert "forge-run:demo" in advice, advice


def test_restart_moves_forge_run_out_of_the_earlier_tab(cfg: Config, herdr: Path) -> None:
    fakeherdr.save(earlier_layout())
    # no forge run holds the project; the note of a plain run says: use --restart
    result = layout.layout(cfg, restart=True)
    assert result.ok, result.message
    assert "pane.close" in [c["command"] for c in do_calls(herdr)]  # the old run pane is closed
    now = tabs(herdr)
    assert "forge-run:demo" in now["run"] and "forge-run:demo" not in now["forge"], now


# ---- forge layout --rebuild: the views again, from scratch ----


def test_rebuild_closes_the_view_tabs_and_makes_them_again(cfg: Config, herdr: Path) -> None:
    # After forge is updated, the panes still run the old code. Done by hand
    # eight times on the first evening: close the view tabs, lay them out again.
    layout.layout(cfg)
    before = {t["name"]: t["id"] for t in state(herdr)["spaces"][0]["tabs"]}
    run_pane = next(
        t["pane"]
        for tab in state(herdr)["spaces"][0]["tabs"]
        for t in tab["terminals"]
        if t["name"] == "forge-run:demo"
    )
    import fcntl

    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (herdr / "calls.jsonl").unlink()
    with (cfg.state_dir / "run.lock").open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)  # forge run is going, in its own tab
        result = layout.layout(cfg, rebuild=True)
    assert result.ok, result.message
    closed = [c["args"] for c in do_calls(herdr) if c["command"] == "tab.close"]
    assert sorted(c["id"] for c in closed) == sorted([before["status"], before["agents"]])
    assert all(c["confirmed"] is True for c in closed)
    after = {t["name"]: t["id"] for t in state(herdr)["spaces"][0]["tabs"]}
    assert set(after) == {"status", "agents", "run"}
    assert after["run"] == before["run"]  # forge run itself was not touched
    assert after["status"] != before["status"] and after["agents"] != before["agents"]
    assert names(herdr) == ALL
    still = [
        t["pane"]
        for tab in state(herdr)["spaces"][0]["tabs"]
        for t in tab["terminals"]
        if t["name"] == "forge-run:demo"
    ]
    assert still == [run_pane]


def test_rebuild_leaves_a_tab_with_something_of_yours_in_it(cfg: Config, herdr: Path) -> None:
    layout.layout(cfg)
    st = state(herdr)
    agents = next(t for t in st["spaces"][0]["tabs"] if t["name"] == "agents")
    agents["terminals"].append(
        {"terminal": "t99", "pane": "p99", "status": "idle", "app": None, "name": "my notes",
         "argv": ["nvim"], "folder": "/x", "sub_agents": []}
    )  # fmt: skip
    fakeherdr.save(st)
    (herdr / "calls.jsonl").unlink()
    result = layout.layout(cfg, rebuild=True)
    assert result.ok
    closed = [c["args"]["id"] for c in do_calls(herdr) if c["command"] == "tab.close"]
    status = next(t for t in st["spaces"][0]["tabs"] if t["name"] == "status")
    assert closed == [status["id"]]  # the agents tab holds a pane that is not forge's
    assert "my notes" in names(herdr)
    assert "agents" in result.message and "not closed" in result.message


def test_rebuild_as_a_dry_run_changes_nothing_and_says_what_it_would_close(
    cfg: Config, herdr: Path
) -> None:
    layout.layout(cfg)
    (herdr / "calls.jsonl").unlink()
    result = layout.layout(cfg, rebuild=True, dry_run=True)
    assert result.ok and do_calls(herdr) == []
    planned = "\n".join(result.data["planned"])
    assert planned.count("tab.close") == 2
    assert '"forge", "board"' in planned and '"forge", "agent"' in planned  # and makes them again
    assert '"forge", "run"' not in planned  # the run tab stays


def test_rebuild_never_starts_forge_run(cfg: Config) -> None:
    # Found on its first real use: forge run had been stopped, and rebuilding
    # the views opened a run tab and started it. Refreshing what you look at
    # must not start paid work.
    steps, notes, after = layout.view_tabs_to_close(cfg, [])
    assert steps == [] and after == []
    plan, said = layout.plan_with_notes(cfg, [], run_held=False, views_only=True)
    assert not any(s.args.get("argv", [])[:2] == ["forge", "run"] for s in plan)
    assert not any(s.args.get("name") == "run" for s in plan)
    assert any("forge run is not running" in note and "forge layout" in note for note in said)
    # the plain command still makes the run tab
    plain = layout.plan_with_notes(cfg, [], run_held=False)[0]
    assert any(s.args.get("argv", [])[:2] == ["forge", "run"] for s in plain)
