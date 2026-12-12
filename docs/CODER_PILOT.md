# Forge reliability and coder pilot

December 11, 2026 • baseline `7886103`

## Decision

Keep the standard coder prompt as the default. Try the shorter instructions on a small project before expanding their use. The offline pilot establishes that Forge can send a smaller brief and FreeHand can complete a scripted shell action. It leaves model quality, latency and savings unmeasured.

## Prompt experiment

Run `uv run python scripts/coder_pilot.py` in this repository. The script generates ten short arithmetic tasks in three situations each. The first starts fresh, the second has a tester file locked, and the third also has uncommitted work. It renders each twice through Forge's real brief builder. It uses a temporary project and an in-memory tracker.

| Measurement across 30 prompts | Standard | Minimal | Reduction |
|---|---:|---:|---:|
| UTF-8 bytes | 147,874 | 63,784 | 56.9% |
| Estimated tokens using tiktoken o200k_base | 35,554 | 15,784 | 55.6% |

The script reports bytes. The token estimate came from separately encoding each rendered prompt and summing by mode. These totals exclude the provider's system message, tools, cached tokens, replies and later turns. The sample repeats ten short specs. Longer specs and project context will dilute the percentage reduction.

To try the shorter prompt, set the following in the project's `forge.toml`. Use an existing routing table if present.

```toml
[routing]
minimal_coder = true
```

Turn it off by removing the key. Only the coder role instructions change. The session brief still includes acceptance criteria, project facts, prior decisions, protected test files and review findings. The engine, its tools, the tester, reviewer, checks, and approval rules stay in place.

## FreeHand smoke test

On macOS, run the following command from this repository.

```sh
uv run --with freehand-ai==0.1.5 python scripts/coder_pilot.py --replay
```

The first use may download dependencies. The script runs the real FreeHand CLI in a temporary directory with a temporary home, a dummy credential and a local HTTP server. A macOS sandbox limits writes to temporary storage and network access to the local endpoint. File reads are not isolated. This fixture is for fixed responses only. It is unsuitable for arbitrary model output or untrusted projects.

The local server supplied a fixed command to write a small Python file, received the tool response, and replied with a final message. The CLI reported a session, a model call, tool start and end, a second model call, text and a final result with status `done`. No external model supplied a solution. The [opt-in FreeHand coder](FREEHAND.md) now runs separately from this replay.

## Reliability changes

- Test proof now treats an unavailable command, empty pytest collection and fixture errors as inconclusive. Strict mode refuses handoff on an inconclusive result. Warning mode reports it. Checks use standard pytest and Vitest summary text. Custom commands should return 0 for success, 1 only for a failing test, and other codes for runner problems. These checks do not establish why every assertion failed.
- Granting extra budget through a budget answer preserves protected test files and the review round count. Separate decisions about changing requirements still use the existing decision workflow.
- `forge plan apply FILE --dry-run` reports changed fields and removed keys. With `--assign`, conflicting tasks stop the operation before creation or assignment. Reconcile the tracker and file explicitly. Forge leaves removed tasks alone and ignores automatic tier changes on work already underway or closed.
- The app keeps a merged task with a `LOOK:` criterion in the inbox until someone selects **I checked the result** or uses `forge done`. This is acknowledgment after merge. It does not hold a merge or produce a preview.
- On new setups with `--no-uv --gate "npm test"`, Forge detects a declared Vitest dependency and uses the npm lockfile. Commit both manifests first in an existing repository. The generated settings use local Vitest for both proof commands and a discoverable `.test.js` reviewer filename. Setup uses `npm ci --ignore-scripts` in fresh checkouts. Projects needing install scripts should review those settings. Existing main-checkout dependencies are preserved.
- For a valid npm package with an unrecognized runner, initialization keeps the supplied gate and warns that automated tester sessions and both proof mechanisms are disabled. Configure the runner explicitly in `[tests]` and `[review]` before relying on independent test proof. Existing Forge projects retain their configuration.

## Validation and next experiment

A local TypeScript project with Vitest 4.1.12 exercised a fresh clone, three worktrees, a passing gate, a failure on the original code, a passing fix, and a reviewer test under its generated filename. A separate run classified a missing import as a broken suite. The browser smoke test exercised the visual acknowledgment and ordinary merged tasks separately.

For a live comparison, pair identical starting commits, acceptance criteria, protected tests, model versions and budgets. Compare standard and minimal Forge first. Add FreeHand only in a disposable environment with independent read and write isolation and explicit spending limits. Evaluate on held-out behavior, regressions, human corrections, elapsed time and cost per accepted task. Report missing prices separately. A shorter prompt alone gives no reason to change the default.

## Check results

The full check passed 1,376 tests plus formatting, lint and strict typing. The final focused run passed 51 tests, including two more cases for primary checkout installation added after full-suite collection. The browser run clicked 38 buttons and sent 14 actions, all accepted. A temporary real bd repository reproduced the plan conflict and confirmed that an unchanged plan is safe to replay.

Two independent review rounds led to regression coverage for quiet pytest output, the Vitest reviewer filename, uncommitted npm manifests, tier promotion during a project and the first gate on a clean clone. The primary checkout now installs missing dependencies without replacing an existing node_modules directory.
