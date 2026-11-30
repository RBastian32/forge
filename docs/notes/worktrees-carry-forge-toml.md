# Every worktree has its own `forge.toml`

`forge.toml` is committed, so each worktree holds a copy. Searching upward from the current folder found the worktree's copy first and made the worktree the "primary checkout": its own `.forge/state`, its own lock. Sessions were not affected (they get `FORGE_PROJECT`), but a person typing `forge run` or `forge status` inside a worktree, or `--project <worktree>`, got a second, empty project.

The earlier test for "forge works inside a worktree" passed because its `forge.toml` was not committed, so the worktree had none.

Fix: `config.find` asks git for the main checkout first and uses its `forge.toml`; the upward search is only for folders outside a repository.

Lesson: build test repositories the way `forge init` builds real ones (with `forge.toml` committed).
