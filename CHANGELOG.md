# Forge releases

Forge uses Git tags for source releases. Run `forge --version` to check an installation and `git describe --tags --always --dirty` to identify a checkout, including commits since the last tag.

## Unreleased

## v0.2.0-rc.1 (2026-12-15)

This release candidate is for testing the Discovery workflow. The Python package and CLI report `0.2.0rc1`.

- Dispatch task-specific Ralph and Alice sessions and scale review capacity on demand.
- Investigate a goal before planning, compare alternative approaches and pass the findings to the planner. Hold dependent work for human verification.
- Preview public research queries and replay saved evidence offline.
- Run constrained experiments on supported Macs. Withhold a recommendation if the experiment cannot substantiate it.
- Compare Claude and Codex routes and track usage per accepted task.

See the [stability evaluation](docs/DISCOVERY_STABILITY.md) for test results and limitations.

## v0.1.0 (2026-12-12)

Initial tagged Forge Studio release with a Mac download, source installation and upgrade instructions.

## Versioning guide

Use `vMAJOR.MINOR.PATCH` for stable tags. Increment the patch for compatible fixes and the minor for new features. While Forge is below 1.0, include breaking changes in a new minor release and document migration steps. Use `-rc.1`, `-rc.2` and so on for testing a candidate. A final release gets its own version commit and tag. Keep existing tags immutable.

### Check out a build

List local tags with `git tag --list 'v*'`. Use a separate working directory to try a version without disturbing your current branch.

```sh
git worktree add --detach ../forge-0.2.0-rc.1 v0.2.0-rc.1
cd ../forge-0.2.0-rc.1
uv run --locked forge --version
```

### Prepare the next tag

1. Set `__version__` in `src/forge/__init__.py` to the Python version, for example `0.2.0rc2` or `0.2.0`. The package, CLI and Mac builder read it from there. The desktop update sequence remains independent.
2. Run `uv lock` and move the relevant notes from Unreleased to a dated heading matching the Git tag.
3. Run `uv run --locked python -m pytest` and `uv build --wheel`. Commit the reviewed release files and check `git status`.
4. Create a local annotated tag on the release commit. For example, for the second candidate use `git tag -a v0.2.0-rc.2 -m "Forge 0.2.0 release candidate 2"`. Confirm it with `git describe --tags --exact-match`.

Publishing a tag, making a GitHub release and distributing a Mac app are separate actions. A local tag is visible only in this repository and its worktrees.
