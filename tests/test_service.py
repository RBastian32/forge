"""`forge service`: the launchd agent, with a temporary HOME and a fake launchctl."""

from __future__ import annotations

import json
import os
import plistlib
import sys
from pathlib import Path

import pytest

from forge import cli, service
from forge.api import Project

from conftest import write_script

FAKE_LAUNCHCTL = r"""
import json, os
from pathlib import Path
root = Path(os.environ["FAKE_LAUNCHCTL_DIR"]); root.mkdir(parents=True, exist_ok=True)
state_path = root / "loaded.json"
loaded = json.loads(state_path.read_text()) if state_path.exists() else {}
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as fh:
    fh.write(json.dumps(args) + "\n")
if args[0] == "bootstrap":
    import plistlib
    plist = plistlib.loads(Path(args[2]).read_bytes())
    if os.environ.get("FAKE_LAUNCHCTL_FAIL"):
        print("Bootstrap failed: 5: Input/output error", file=sys.stderr); sys.exit(5)
    loaded[f"{args[1]}/{plist['Label']}"] = plist
    state_path.write_text(json.dumps(loaded)); sys.exit(0)
if args[0] == "bootout":
    if args[1] not in loaded:
        print("Boot-out failed: 3: No such process", file=sys.stderr); sys.exit(3)
    del loaded[args[1]]; state_path.write_text(json.dumps(loaded)); sys.exit(0)
if args[0] == "print":
    if args[1] not in loaded:
        print(f'Could not find service "{args[1]}"', file=sys.stderr); sys.exit(113)
    print(f"{args[1]} = {{\n\tstate = running\n\tpid = 4242\n\tlast exit code = 0\n}}"); sys.exit(0)
sys.exit(1)
"""


@pytest.fixture
def launchctl(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "launchctl"
    monkeypatch.setenv("FAKE_LAUNCHCTL_DIR", str(root))
    write_script(fake_bin / "launchctl", FAKE_LAUNCHCTL)
    return root


def calls(root: Path) -> list[list[str]]:
    path = root / "calls.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def test_install_writes_a_plist_in_the_temporary_home_and_loads_it(
    project: Project, launchctl: Path
) -> None:
    result = service.install(project)
    assert result.ok, result.message
    path = Path(result.data["plist"])
    home = Path(os.environ["HOME"])
    assert path == home / "Library" / "LaunchAgents" / "com.forge.demo.plist"
    plist = plistlib.loads(path.read_bytes())
    assert plist["Label"] == "com.forge.demo" and plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}  # restart after a crash only
    assert plist["ProgramArguments"] == [
        sys.executable,
        "-m",
        "forge",
        "run",
        "--service",
        "--project",
        str(project.cfg.primary),
    ]
    assert plist["WorkingDirectory"] == str(project.cfg.primary)
    assert plist["StandardOutPath"] == str(home / "Library" / "Logs" / "forge" / "demo.log")
    assert plist["StandardErrorPath"] == plist["StandardOutPath"]
    assert plist["EnvironmentVariables"]["PATH"] == os.environ["PATH"]
    assert (home / "Library" / "Logs" / "forge").is_dir()
    uid = os.getuid()
    assert calls(launchctl)[-1] == ["bootstrap", f"gui/{uid}", str(path)]
    assert "starts now and at every login" in result.message


def test_no_secret_is_written_into_the_plist(
    project: Project, launchctl: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:secret-secret-secret")
    monkeypatch.setenv("GH_TOKEN", "ghp_secret")
    result = service.install(project)
    text = Path(result.data["plist"]).read_text()
    assert "123456789:secret-secret-secret" not in text and "ghp_secret" not in text
    assert "TELEGRAM" not in text and "GH_TOKEN" not in text


def test_direnv_supplies_the_secrets_when_the_project_has_an_envrc(
    project: Project, launchctl: Path, fake_bin: Path
) -> None:
    write_script(fake_bin / "direnv", "sys.exit(0)\n")
    assert service.program(project.cfg)[0] == sys.executable  # no .envrc: no direnv
    (project.cfg.primary / ".envrc").write_text("export TELEGRAM_BOT_TOKEN=x\n")
    argv = service.program(project.cfg)
    assert argv[:3] == [str(fake_bin / "direnv"), "exec", str(project.cfg.primary)]
    assert argv[3:6] == [sys.executable, "-m", "forge"]


def test_installing_again_reloads_instead_of_duplicating(project: Project, launchctl: Path) -> None:
    service.install(project)
    again = service.install(project)
    assert again.ok and again.data["reinstalled"] is True
    kinds = [c[0] for c in calls(launchctl)]
    # the extra print is the wait for launchd to finish unloading the old agent
    assert kinds == ["print", "bootstrap", "print", "bootout", "print", "bootstrap"]
    assert len(json.loads((launchctl / "loaded.json").read_text())) == 1


def test_a_load_failure_is_reported_with_launchctls_words(
    project: Project, launchctl: Path, monkeypatch
) -> None:
    monkeypatch.setenv("FAKE_LAUNCHCTL_FAIL", "1")
    result = service.install(project)
    assert not result.ok and "Input/output error" in result.message


def test_status_and_uninstall(project: Project, launchctl: Path) -> None:
    before = service.status(project)
    assert before.data["installed"] is False and "not installed" in before.message
    service.install(project)
    now = service.status(project)
    assert now.data["loaded"] is True and now.data["state"] == "running" and now.data["pid"] == 4242
    assert "forge run for this project: not running" in now.message
    gone = service.uninstall(project)
    assert gone.ok and gone.data["removed"] is True
    assert not Path(now.data["plist"]).exists()
    assert json.loads((launchctl / "loaded.json").read_text()) == {}
    assert service.uninstall(project).data["removed"] is False


def test_install_says_so_when_a_manual_run_holds_the_project(
    project: Project, launchctl: Path
) -> None:
    from forge.dispatcher import Dispatcher

    d = Dispatcher(project, log=lambda text: None)
    d.acquire_lock()
    try:
        result = service.install(project)
        assert "holds this project now" in result.message
        assert service.status(project).data["running"] is True
    finally:
        d.shutdown()


def test_the_service_run_exits_cleanly_when_forge_already_runs(
    bd_project: Project, repo: Path, capsys
) -> None:
    """Otherwise launchd would start it again every 30 seconds."""
    from forge.dispatcher import Dispatcher

    d = Dispatcher(bd_project, log=lambda text: None)
    d.acquire_lock()
    try:
        assert cli.main(["run", "--service", "--once", "--project", str(repo)]) == 0
        assert "already running" in capsys.readouterr().out
        assert cli.main(["run", "--once", "--project", str(repo)]) == 1
    finally:
        d.shutdown()


def test_names_with_odd_characters_make_a_safe_label(project: Project) -> None:
    import dataclasses

    odd = dataclasses.replace(
        project.cfg, project=dataclasses.replace(project.cfg.project, name="my app (v2)")
    )
    assert service.label(odd) == "com.forge.my-app-v2"


def test_the_command_line(repo: Path, fake_bd: Path, launchctl: Path) -> None:
    assert cli.main(["service", "install", "--no-start", "--project", str(repo)]) == 0
    assert [c[0] for c in calls(launchctl)] == ["print"]  # written, not loaded
    assert cli.main(["service", "status", "--json", "--project", str(repo)]) == 0
    assert cli.main(["service", "uninstall", "--project", str(repo)]) == 0
