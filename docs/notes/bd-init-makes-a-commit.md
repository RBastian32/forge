# `bd init` makes a commit of its own

**What happened.** `forge init` followed bootstrap.sh's rule "make the first commit if the repository has none". But `bd init` commits its own files during setup, so by the time init reached that step the repository already had a commit, the step was skipped, and `forge.toml`, `pyproject.toml` and the rest were never committed. The worktrees were then created from a commit without the project's files, and `uv sync` failed in each of them. The unit tests passed, because the fake `bd init` made no commit. It only showed when `scripts/smoke.sh --setup-only` ran init against the real git, uv and bd.

**What forge does now.** `forge init` records which paths were already uncommitted before it started, and at the end commits exactly the paths that it (and the tools it ran) changed: everything in a new repository, and never the person's own uncommitted work in an existing one.

**The lesson.** Run setup code against the real tools at least once; a fake that does less than the real tool hides this kind of ordering bug. `scripts/smoke.sh --setup-only` does that without starting a model session.
