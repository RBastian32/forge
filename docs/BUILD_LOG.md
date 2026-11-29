# Build log

One short entry per milestone: what was built, the test count, what is left. The newest entry is at the bottom. If the build stops part-way, the last entry says where to pick up.

## Before milestone 1 (2026-11-29)

- Read the brief, everything in `docs/evidence/`, and loop-engineering (`run.sh` in full, the README's routing-state table, the feature inventory for the rest).
- Probed the real tools on the Mac without calling a model: `bd` 1.3.4 (atomic `bd update`, JSON shapes, worktree sharing, which files change on a write), Claude Code 2.1.332 flags (`--max-turns` exists though it is not in `--help`), Codex 0.172.0, agy 1.5.20, `herdr-app`.
- Wrote `docs/ARCHITECTURE.md` and `docs/DECISIONS.md`.
- Next: milestone 1 (config, bd wrapper, state machine, the `forge` state subcommands).
