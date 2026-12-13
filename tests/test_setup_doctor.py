"""forge doctor: independent checks, each with a name, a detail and a fix."""

from __future__ import annotations

import argparse
import http.server
import importlib.util
import json
import os
import threading
from pathlib import Path

import pytest
from setup_fakes import install, install_gh

import forge
from forge import cli, routing
from forge import config as config_mod
from forge.config import Config
from forge.setup.cli import register
from forge.setup.doctor import doctor
from forge.setup.init import init

from conftest import git, write_script

EXTRA = '\n[telegram]\nenabled = false\n[routing.hard.reviewer]\nengine = "claude"\nmodel = "m"\n'


def by_name(result) -> dict[str, dict]:
    return {c["name"]: c for c in result.data["checks"]}


def commit_all(cfg: Config) -> None:
    git(cfg.primary, "add", "-A")
    git(cfg.primary, "commit", "-q", "-m", "tweak")


def rewrite(cfg: Config, extra: str) -> Config:
    path = cfg.primary / "forge.toml"
    path.write_text(path.read_text() + extra)
    commit_all(cfg)
    return config_mod.load(path)


@pytest.fixture
def healthy(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """A project where every check passes, on fakes."""
    install(fake_bin, "claude")
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    result = init(
        tmp_path / "proj", name="demo", prefix="dm", human="sam", mode="local", gate="true"
    )
    assert result.ok, result.message
    cfg = rewrite(config_mod.load(tmp_path / "proj" / "forge.toml"), EXTRA)
    (Path.home() / ".claude-local").mkdir()
    monkeypatch.setattr(routing, "local_health", lambda cfg, **kw: (True, "ok"))
    from forge import env

    for name in env.secrets_in(os.environ):
        monkeypatch.delenv(name)
    return cfg


def test_everything_is_green_on_a_healthy_setup(healthy: Config) -> None:
    result = doctor(healthy)
    bad = [c for c in result.data["checks"] if not c["ok"]]
    assert result.ok and not bad, bad
    assert result.code == 0
    names = by_name(result)
    for expected in ("forge.toml", "tool git", "tool claude", "bd", "primary checkout", "drift"):
        assert expected in names
    for check in result.data["checks"]:
        assert set(check) >= {"name", "ok", "detail", "fix"}


def test_doctor_takes_a_directory_too(healthy: Config) -> None:
    assert doctor(healthy.primary).ok


def test_a_missing_required_tool_fails_with_a_fix(healthy: Config, fake_bin: Path) -> None:
    (fake_bin / "bd").unlink()
    result = doctor(healthy)
    checks = by_name(result)
    assert not result.ok and result.code == 1
    assert checks["tool bd"]["ok"] is False and "install" in checks["tool bd"]["fix"]
    assert checks["bd"]["ok"] is False and checks["bd"]["fix"]


def test_codex_is_required_only_when_a_route_uses_it(healthy: Config) -> None:
    assert by_name(doctor(healthy))["tool codex"]["required"] is False
    path = healthy.primary / "forge.toml"
    text = path.read_text().replace('engine = "claude"\nmodel = "m"', 'engine = "codex"')
    path.write_text(text)
    cfg = config_mod.load(path)
    result = doctor(cfg)
    codex = by_name(result)["tool codex"]
    assert codex["required"] is True and codex["ok"] is False and not result.ok


def test_an_invalid_forge_toml_is_reported_and_tools_are_still_checked(tmp_path: Path) -> None:
    (tmp_path / "forge.toml").write_text("[project]\nbogus = 1\n")
    result = doctor(tmp_path)
    checks = by_name(result)
    assert not checks["forge.toml"]["ok"] and checks["forge.toml"]["fix"]
    assert "tool git" in checks and "bd" not in checks
    assert result.code == 1


def test_a_missing_worktree_fails(healthy: Config) -> None:
    import subprocess

    gone = healthy.reviewer_worktree()
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(gone)], cwd=healthy.primary, check=True
    )
    check = by_name(doctor(healthy))["reviewer worktree"]
    assert not check["ok"] and "forge update" in check["fix"]


def test_a_directory_that_is_not_a_worktree_of_this_repo_fails(healthy: Config) -> None:
    import shutil
    import subprocess

    path = healthy.merge_worktree()
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(path)], cwd=healthy.primary, check=True
    )
    shutil.copytree(healthy.primary, path, ignore=shutil.ignore_patterns(".git"))
    check = by_name(doctor(healthy))["merge worktree"]
    assert not check["ok"] and "not a worktree" in check["detail"]


def test_a_dirty_primary_checkout_is_a_warning_not_a_failure(healthy: Config) -> None:
    (healthy.primary / "pyproject.toml").write_text("# edited\n")
    result = doctor(healthy)
    check = by_name(result)["primary checkout"]
    assert not check["ok"] and check["required"] is False
    assert result.ok and result.data["warnings"] >= 1


def test_beads_permissions_warn_when_open_to_others(healthy: Config) -> None:
    (healthy.primary / ".beads").chmod(0o755)
    check = by_name(doctor(healthy))[".beads permissions"]
    assert not check["ok"] and "chmod 700" in check["fix"]


def test_the_local_engine_is_checked_when_a_route_uses_it(
    healthy: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routing, "local_health", lambda cfg, **kw: (False, "tunnel is down"))
    check = by_name(doctor(healthy))["local engine"]
    assert not check["ok"] and "tunnel is down" in check["detail"] and check["fix"]
    (Path.home() / ".claude-local").rmdir()
    assert not by_name(doctor(healthy))["local config dir"]["ok"]


def test_no_local_checks_when_no_route_uses_the_local_engine(healthy: Config) -> None:
    path = healthy.primary / "forge.toml"
    path.write_text(
        path.read_text() + '\n[routing.trivial.coder]\nengine = "claude"\nmodel = "m"\n'
    )
    assert "local engine" not in by_name(doctor(config_mod.load(path)))


def test_fw_is_checked_with_its_own_preflight(healthy: Config, fake_bin: Path) -> None:
    write_script(fake_bin / "fw", 'print("fw 1.0") if "--version" in sys.argv else sys.exit(1)\n')
    path = healthy.primary / "forge.toml"
    path.write_text(path.read_text() + '\n[routing.trivial.coder]\nengine = "fw"\nmodel = "m1"\n')
    result = doctor(config_mod.load(path))
    check = by_name(result)["fw m1"]
    assert not check["ok"] and check["fix"]
    assert by_name(result)["tool fw"]["required"] is True


def test_a_sandbox_that_is_off_is_named(healthy: Config) -> None:
    cfg = rewrite(healthy, '\n[engines.claude]\nbin = "claude"\nsandbox = "off"\n')
    check = by_name(doctor(cfg))["sandbox"]
    assert not check["ok"] and "claude" in check["detail"] and check["required"] is False


def test_secret_looking_variables_are_named_but_never_shown(
    healthy: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_SERVICE_API_KEY", "hunter2-value")
    result = doctor(healthy)
    check = by_name(result)["secrets in this shell"]
    assert not check["ok"] and "MY_SERVICE_API_KEY" in check["detail"]
    assert "hunter2-value" not in json.dumps(result.data) + result.message


def test_drift_is_a_check_with_the_update_fix(
    healthy: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forge, "__version__", "9.9.9")
    check = by_name(doctor(healthy))["drift"]
    assert not check["ok"] and check["fix"] == "forge update"


def test_the_session_shim_must_be_creatable(healthy: Config) -> None:
    healthy.state_dir.mkdir(parents=True, exist_ok=True)
    (healthy.state_dir / "bin").write_text("in the way")
    check = by_name(doctor(healthy))["session shim"]
    assert not check["ok"] and check["required"] is True


def test_usage_sources_are_information(healthy: Config) -> None:
    check = by_name(doctor(healthy))["usage sources"]
    assert check["ok"] and "claude" in check["detail"]


def test_telegram_variables_are_checked_without_printing_them(
    healthy: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = healthy.primary / "forge.toml"
    text = path.read_text().replace(
        "[telegram]\nenabled = false",
        '[telegram]\nenabled = true\ntoken_env = "BOT_X"\nchat_id_env = "CHAT_X"\n'
        'user_id_env = "USER_X"',
    )
    path.write_text(text)
    cfg = config_mod.load(path)
    missing = by_name(doctor(cfg))["telegram"]
    assert not missing["ok"] and "BOT_X" in missing["detail"] and missing["fix"]
    for name, value in (("BOT_X", "secret-bot-value"), ("CHAT_X", "1"), ("USER_X", "2")):
        monkeypatch.setenv(name, value)
    result = doctor(cfg)
    assert by_name(result)["telegram"]["ok"]
    assert "secret-bot-value" not in json.dumps(result.data) + result.message


def test_telegram_online_calls_getme_or_reports_not_installed(
    healthy: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true, "result": {"username": "forge_test_bot"}}')

        def do_POST(self) -> None:  # the notifier posts
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.do_GET()

        def log_message(self, *a: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        path = healthy.primary / "forge.toml"
        path.write_text(
            path.read_text().replace(
                "[telegram]\nenabled = false",
                '[telegram]\nenabled = true\ntoken_env = "BOT_X"\nchat_id_env = "CHAT_X"\n'
                f'user_id_env = "USER_X"\napi_url = "http://127.0.0.1:{server.server_port}"',
            )
        )
        for name, value in (("BOT_X", "tok123"), ("CHAT_X", "1"), ("USER_X", "2")):
            monkeypatch.setenv(name, value)
        result = doctor(config_mod.load(path), online=True)
    finally:
        server.shutdown()
    check = by_name(result)["telegram"]
    assert check["ok"]
    if importlib.util.find_spec("forge.telegram") is None:
        assert "not installed" in check["detail"] and not seen
    else:
        assert seen == ["/bottok123/getMe"]
    assert "tok123" not in json.dumps(result.data) + result.message


def test_pr_mode_checks_the_account_and_never_prints_the_token(
    fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(fake_bin, "claude", "codex")
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")
    install_gh(fake_bin, tmp_path / "gh", monkeypatch)
    root = tmp_path / "prproj"
    assert init(
        root, name="demo", prefix="dm", human="sam", mode="pr", github_account="octo", gate="true",
        github="off",
    ).ok  # fmt: skip
    git(root, "remote", "add", "origin", "git@github.com:octo/demo.git")
    monkeypatch.setattr(routing, "local_health", lambda cfg, **kw: (True, "ok"))
    monkeypatch.setenv("FAKE_SSH_ACCOUNT", "octo")
    good = doctor(root)
    assert by_name(good)["github account"]["ok"]
    monkeypatch.setenv("FAKE_SSH_ACCOUNT", "mallory")
    wrong = doctor(root)
    check = by_name(wrong)["github account"]
    assert not check["ok"] and "mallory" in check["detail"] and not wrong.ok
    monkeypatch.setenv("FAKE_GH_ACCOUNTS", "")
    nothing = doctor(root)
    assert not by_name(nothing)["github account"]["ok"]
    for result in (good, wrong, nothing):
        assert "token-of-octo" not in json.dumps(result.data) + result.message


def test_the_cli_prints_json_and_exits_one_on_a_failure(
    healthy: Config, fake_bin: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()

    def add(name, handler, help):
        p = sub.add_parser(name)
        p.add_argument("--json", action="store_true")
        p.add_argument("--project")
        p.set_defaults(handler=handler)
        return p

    register(add)
    args = parser.parse_args(["doctor", "--json", "--project", str(healthy.primary)])
    assert cli.emit(args.handler(args), True) == 0
    assert json.loads(capsys.readouterr().out)["checks"]
    (fake_bin / "claude").unlink()
    assert cli.emit(args.handler(args), True) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_more_reviewers_are_provisioned_and_checked(healthy: Config) -> None:
    from forge.setup.update import create_worktrees, drift

    path = healthy.primary / "forge.toml"
    path.write_text(path.read_text().replace("[slots]", "[slots]\nreviewer = 2"))
    cfg = config_mod.load(path)
    extra = cfg.worktree_root / "review-2"
    assert f"missing worktree {extra}" in drift(cfg)
    assert not by_name(doctor(cfg))["reviewer worktree 2"]["ok"]
    assert create_worktrees(cfg) == [(extra, "")]
    from forge import gitops

    assert gitops.owns_worker(cfg.primary, extra)
    assert by_name(doctor(cfg))["reviewer worktree 2"]["ok"]
    assert f"missing worktree {extra}" not in drift(cfg)
