# Conventions for a forge module

Written for anyone (person or agent) adding a module to forge. Read `docs/ARCHITECTURE.md` first.

## Shape

- Python 3.13, standard library only at run time. No new dependencies.
- `ruff` (line length 100, rules E, F, I, B, UP, SIM) and `mypy --strict` must pass.
- A command is a function that takes a `Project` (`forge.api`) and returns a `Result` (`ok`, `message`, `code`, `data`). It never prints. The CLI prints `result.message`, or `result.to_json()` with `--json`, so `data` must hold everything a UI would need.
- State lives in bd (through `project.tracker`, a `forge.beads.Tracker`) or in files under `.forge/state` (through `project.store`, a `forge.records.Store`). Nothing important is kept only in memory. Append to the event stream with `project.store.event(type, **fields)` when something happens that a live view should show.
- A bead changes state only through `forge.actions.transition(...)` or one of the functions in `forge.actions`, `forge.review`, `forge.planner`. Never write `loop:` labels directly.
- Configuration comes from `project.cfg` (`forge.config.Config`). If you need a new setting, say so in your report; do not read environment variables for settings.
- Paths that belong to the user's machine (`~/.cache/...`, `~/.codex/...`, `~/Library/...`) must be settings with defaults, or derived from `Path.home()`, so that tests with a temporary `HOME` never touch the real one.
- Secrets (`TELEGRAM_*`, tokens) are never printed, logged, or written to a file, and never reach a session.

## The CLI

Each module that adds commands has a function:

```python
def register(add: Any) -> None:
    p = add("name", handler, "One-line help.")
    p.add_argument(...)
```

`add(name, handler, help)` returns an `argparse` subparser that already has `--json` and `--project`. A handler takes the parsed `argparse.Namespace` and returns a `Result`. Get the project with `forge.cli._project(args)`, the caller with `forge.cli._ctx(args)`, and refuse agent sessions for human-only commands with `forge.cli._human_only(args, "name")`. Raise `forge.cli.UsageError("...")` for bad arguments. Import heavy modules inside the handler, not at the top of the file: agents run `forge` many times per bead and start-up time matters.

## Tests

- Tests never call a model, never use the network (a local HTTP server on 127.0.0.1 is fine), and never touch the real home directory: the autouse fixture in `tests/conftest.py` sets `HOME` to a temporary folder and removes `FORGE_*`, `TELEGRAM_*`, `GH_TOKEN` from the environment.
- Fixtures in `tests/conftest.py`: `repo` (a git checkout with a `forge.toml`), `cfg`, `project` (in-memory tracker), `fast_project` (file-backed tracker that the fake `bd` binary also reads), `bd_project` (drives the fake `bd`), `worktree`, `fake_bin` (a directory at the front of `PATH`), `engines` (fake `claude`, `codex`, `agy`; see `tests/fakeengine.py`), and the helpers `git`, `commit_file`, `write_script` (an executable Python script that can import `forge` and the test helpers).
- Fake a tool by writing a script into `fake_bin` with `write_script`. A fake must refuse what the real tool refuses, not only accept what it accepts.
- Test names say what is true: `test_a_reply_from_another_sender_is_ignored`, not `test_reply_3`.
- Run only what you changed while working: `uv run pytest tests/test_yours.py -o addopts="" -q -n 4`. Run `scripts/check.sh --fast` once at the end.

## Working next to others

Several modules may be written at the same time in the same checkout. Create new files; do not edit or reformat existing ones (run `ruff format` on your own files only). If an existing file needs a change, describe the exact change in your report. Do not commit.
