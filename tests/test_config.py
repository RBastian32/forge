from __future__ import annotations

from pathlib import Path

import pytest

from forge import config as config_mod
from forge.config import ConfigError, parse_duration, render_facts

MIN = {"project": {"bead_prefix": "tst", "human": "sam"}, "ship": {"mode": "local"}}


def load(data: dict, tmp_path: Path) -> config_mod.Config:
    return config_mod.from_dict(data, tmp_path / "demo")


def errors(data: dict, tmp_path: Path) -> list[str]:
    with pytest.raises(ConfigError) as exc:
        load(data, tmp_path)
    return exc.value.errors


def test_minimal_config_gets_the_brief_defaults(tmp_path: Path) -> None:
    cfg = load(MIN, tmp_path)
    assert cfg.project.name == "demo"
    r = cfg.routing
    assert r.trivial.coder.engine == "claude-local"
    assert r.trivial.reviewer.mode == "quick"
    assert (r.standard.coder.model, r.standard.coder.effort) == ("claude-sonnet-5-5", "medium")
    assert (r.hard.coder.model, r.hard.coder.effort) == ("claude-opus-5-5", "high")
    assert (r.hard.reviewer.engine, r.hard.reviewer.mode) == ("codex", "full")
    assert (r.judge.model, r.judge.effort) == ("claude-opus-5-5", "medium")
    assert r.classifier.model == "claude-haiku-5-5"
    assert cfg.local.base_url == "http://127.0.0.1:11436"
    assert cfg.local.max_context_tokens == 65536
    assert cfg.rate_limits.on_limit == "wait"


def test_every_problem_is_reported_with_its_key_path(tmp_path: Path) -> None:
    bad = {
        "project": {"bead_prefix": "Bad Prefix", "humann": "sam", "gate_timeout": "soon"},
        "ship": {"mode": "pr"},
        "slots": {"coder": 0},
        "routing": {"standard": {"coder": {"engine": "gpt", "effort": 3}}},
        "nonsense": 1,
    }
    found = errors(bad, tmp_path)
    text = "\n".join(found)
    assert "project.humann: unknown key (did you mean human?)" in text
    assert "project.bead_prefix: must be 2-12 lowercase" in text
    assert "project.human: required" in text
    assert "project.gate_timeout:" in text
    assert "ship.github_account: required in pr mode" in text
    assert "slots.coder: must be at least 1" in text
    assert "routing.standard.coder.engine: must be one of 'claude', 'claude-local'" in text
    assert "routing.standard.coder.effort: must be one of" in text
    assert "nonsense: unknown key" in text


def test_wrong_types_are_named(tmp_path: Path) -> None:
    found = errors(
        {**MIN, "slots": {"coder": "two"}, "sandbox": {"allowed_domains": "x"}}, tmp_path
    )
    assert "slots.coder: expected a whole number (got 'two')" in found
    assert "sandbox.allowed_domains: expected a list of a string" in found


def test_agent_names_must_differ(tmp_path: Path) -> None:
    found = errors({**MIN, "agents": {"coder": "sam"}}, tmp_path)
    assert any("must be different" in e for e in found)


def test_fallback_mode_needs_a_fallback_list(tmp_path: Path) -> None:
    found = errors({**MIN, "rate_limits": {"on_limit": "fallback"}}, tmp_path)
    assert any("needs at least one" in e for e in found)
    cfg = load(
        {
            **MIN,
            "rate_limits": {"on_limit": "fallback", "fallback": {"coder": [{"engine": "codex"}]}},
        },
        tmp_path,
    )
    assert cfg.rate_limits.fallback.coder[0].engine == "codex"


def test_worktree_paths_default_beside_the_primary_and_can_be_listed(tmp_path: Path) -> None:
    cfg = load(MIN, tmp_path)
    root = tmp_path / "demo-forge"
    assert cfg.coder_worktrees() == [root / "coder-1", root / "coder-2"]
    assert cfg.reviewer_worktree() == root / "review"
    assert cfg.merge_worktree() == root / "merge"
    cfg = load(
        {
            **MIN,
            "slots": {"coder": 1},
            "worktrees": {"coder": ["../demo-ralph"], "reviewer": "../demo-alice"},
        },
        tmp_path,
    )
    assert cfg.coder_worktrees() == [(tmp_path / "demo-ralph").resolve()]
    assert cfg.reviewer_worktree() == (tmp_path / "demo-alice").resolve()
    found = errors({**MIN, "worktrees": {"coder": ["../one"]}}, tmp_path)
    assert any("worktrees.coder: lists 1 paths but slots.coder is 2" in e for e in found)


def test_roles_and_names(tmp_path: Path) -> None:
    cfg = load(MIN, tmp_path)
    assert cfg.agent_name("coder") == "Ralph"
    assert cfg.agent_name("human") == "sam"
    assert cfg.role_of("Alice") == "reviewer"
    assert cfg.role_of("sam") == "human"
    assert cfg.role_of("stranger") is None
    assert cfg.role_of("") is None


def test_durations() -> None:
    assert parse_duration("90") == 90
    assert parse_duration("30m") == 1800
    assert parse_duration("2h") == 7200
    assert parse_duration("0") == 0
    with pytest.raises(ValueError):
        parse_duration("1.5h")


def test_local_engine_gets_its_own_timeout(tmp_path: Path) -> None:
    cfg = load(MIN, tmp_path)
    assert cfg.session_timeout("claude") == 7200
    assert cfg.session_timeout("claude-local") == 10800


def test_facts_name_the_gate_people_and_ship_mode(tmp_path: Path) -> None:
    cfg = load({**MIN, "project": {**MIN["project"], "facts": "Firmware is in fw/."}}, tmp_path)
    facts = render_facts(cfg)
    assert "`uv run ruff check && uv run pytest -q`" in facts
    assert "Ralph codes, Alice reviews, sam is the human" in facts
    assert "Do not merge or push" in facts
    assert "Firmware is in fw/." in facts
    pr = load({**MIN, "ship": {"mode": "pr", "github_account": "octo"}}, tmp_path)
    assert "Do not push or use `gh` yourself" in render_facts(pr)


def test_load_reports_a_missing_or_broken_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="forge init"):
        config_mod.load(tmp_path / "forge.toml")
    (tmp_path / "forge.toml").write_text("[project\n")
    with pytest.raises(ConfigError, match="not valid TOML"):
        config_mod.load(tmp_path / "forge.toml")


def test_the_init_template_is_valid(tmp_path: Path) -> None:
    text = config_mod.default_toml(
        name="demo", prefix="dm", human="sam", mode="pr", github_account="octo"
    )
    (tmp_path / "forge.toml").write_text(text)
    cfg = config_mod.load(tmp_path / "forge.toml")
    assert cfg.ship.github_account == "octo"
    assert cfg.primary == tmp_path.resolve()


def test_find_prefers_the_session_variable_then_walks_up(
    tmp_path: Path, repo: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    assert config_mod.find(sub) == repo / "forge.toml"
    # a worktree of the same repository finds the primary's file even before
    # it has checked out a commit that contains one
    (worktree / "forge.toml").unlink()
    assert config_mod.find(worktree).resolve() == (repo / "forge.toml").resolve()
    monkeypatch.setenv("FORGE_PROJECT", str(tmp_path / "elsewhere"))
    assert config_mod.find(sub) == tmp_path / "elsewhere" / "forge.toml"


def test_setting_one_key_of_a_route_keeps_the_other_defaults(tmp_path: Path) -> None:
    cfg = load(
        {
            **MIN,
            "routing": {
                "trivial": {"coder": {"engine": "claude", "model": "claude-haiku-5-5"}},
                "standard": {"coder": {"effort": "high"}},
                "judge": {"effort": "high"},
            },
            "budget": {"coder": {"max_usd": 2.5}},
        },
        tmp_path,
    )
    r = cfg.routing
    assert (r.trivial.reviewer.model, r.trivial.reviewer.mode) == ("claude-sonnet-5-5", "quick")
    assert (r.standard.coder.model, r.standard.coder.effort) == ("claude-sonnet-5-5", "high")
    assert (r.judge.model, r.judge.effort) == ("claude-opus-5-5", "high")
    assert r.hard.reviewer.engine == "codex"
    assert (cfg.budget.coder.max_turns, cfg.budget.coder.max_usd) == (80, 2.5)


def test_values_that_would_break_later_are_rejected(tmp_path: Path) -> None:
    found = errors(
        {
            **MIN,
            "project": {**MIN["project"], "base": ""},
            "worktrees": {"merge": ".", "reviewer": "../same", "coder": ["../same", "../b"]},
            "session": {"max_failures": 0},
            "dispatch": {"poll": "0"},
            "local": {"base_url": "nonsense", "max_context_tokens": -5},
            "slots": {"coder": 2},
        },
        tmp_path,
    )
    text = "\n".join(found)
    assert "project.base: required" in text
    assert "worktrees: every worktree needs its own directory" in text
    assert "worktrees: a worktree cannot be the primary checkout itself" in text
    assert "session.max_failures: must be at least 1" in text
    assert "dispatch.poll: must be more than 0" in text
    assert "local.base_url: must start with http" in text
    assert "local.max_context_tokens: must be at least 1024" in text


def test_the_fw_engine_needs_a_model(tmp_path: Path) -> None:
    found = errors({**MIN, "routing": {"standard": {"coder": {"engine": "fw"}}}}, tmp_path)
    assert any("routing.standard.coder.model: the fw engine needs a model" in e for e in found)
    cfg = load(
        {**MIN, "routing": {"standard": {"coder": {"engine": "fw", "model": "glm-fast-latest"}}}},
        tmp_path,
    )
    assert cfg.routing.standard.coder.label() == "cc@fw/glm-fast-latest"
    assert cfg.routing.standard.simplify is False


def test_changing_only_the_engine_does_not_keep_the_other_engines_model(tmp_path: Path) -> None:
    cfg = load({**MIN, "routing": {"standard": {"coder": {"engine": "codex"}}}}, tmp_path)
    assert (cfg.routing.standard.coder.model, cfg.routing.standard.coder.effort) == ("", "medium")
    same = load({**MIN, "routing": {"standard": {"coder": {"engine": "claude"}}}}, tmp_path)
    assert same.routing.standard.coder.model == "claude-sonnet-5-5"


def test_session_logs_can_be_put_elsewhere(tmp_path: Path) -> None:
    cfg = load(MIN, tmp_path)
    assert cfg.logs_dir == tmp_path / "demo" / ".forge" / "logs"
    moved = load({**MIN, "paths": {"logs": "/var/tmp/forge-logs"}}, tmp_path)
    assert moved.logs_dir == Path("/var/tmp/forge-logs")
    relative = load({**MIN, "paths": {"logs": "../logs"}}, tmp_path)
    assert relative.logs_dir == (tmp_path / "logs").resolve()


def test_inside_a_worktree_the_project_is_still_the_primary_checkout(
    repo: Path, worktree: Path, monkeypatch
) -> None:
    """forge.toml is committed, so the worktree has its own copy. A command
    typed there must not become a second project with its own state and lock."""
    from forge import config as config_mod

    monkeypatch.delenv("FORGE_PROJECT", raising=False)
    assert (worktree / "forge.toml").is_file()
    assert config_mod.find(worktree) == repo.resolve() / "forge.toml"
    (worktree / "src").mkdir(exist_ok=True)
    assert config_mod.find(worktree / "src") == repo.resolve() / "forge.toml"
    cfg = config_mod.load(config_mod.find(worktree))
    assert cfg.primary == repo.resolve() and cfg.state_dir == repo.resolve() / ".forge" / "state"
    # outside any repository the search upward still applies
    plain = repo.parent / "plain" / "deep"
    plain.mkdir(parents=True)
    (repo.parent / "plain" / "forge.toml").write_text((repo / "forge.toml").read_text())
    assert config_mod.find(plain) == (repo.parent / "plain" / "forge.toml").resolve()


def test_reviewer_slots_are_opt_in_and_isolated(tmp_path: Path) -> None:
    cfg = load(MIN, tmp_path)
    assert cfg.slots.reviewer == 1
    assert cfg.reviewer_worktrees() == [cfg.reviewer_worktree()]
    cfg = load({**MIN, "slots": {"reviewer": 2}, "worktrees": {"reviewer": "../alice"}}, tmp_path)
    assert cfg.reviewer_worktrees() == [tmp_path / "alice", tmp_path / "alice-2"]
    for n in [0, 17]:
        assert "slots.reviewer: must be at least 1" in " ".join(
            errors({**MIN, "slots": {"reviewer": n}}, tmp_path)
        )
    collision = {"reviewer": "../alice", "merge": "../alice-2"}
    assert "every worktree needs its own directory" in " ".join(
        errors({**MIN, "slots": {"reviewer": 2}, "worktrees": collision}, tmp_path)
    )


@pytest.mark.parametrize("target", ["demo", "demo-forge/review", "demo-forge/merge"])
def test_review_checkout_must_not_alias_another_checkout(tmp_path: Path, target: str) -> None:
    root = tmp_path / "demo-forge"
    root.mkdir()
    dest = tmp_path / target
    dest.mkdir()
    (root / "review-2").symlink_to(dest, target_is_directory=True)
    found = errors({**MIN, "slots": {"reviewer": 2}}, tmp_path)
    assert any("worktrees:" in e for e in found)


def test_reviewer_pool_rejects_a_filesystem_root(tmp_path: Path) -> None:
    for n in (1, 2):
        found = errors(
            {**MIN, "slots": {"reviewer": n}, "worktrees": {"reviewer": tmp_path.anchor}}, tmp_path
        )
        assert "worktrees.reviewer" in " ".join(found)
