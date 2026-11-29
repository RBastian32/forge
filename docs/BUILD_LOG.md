# Build log

One short entry per milestone: what was built, the test count, what is left. The newest entry is at the bottom. If the build stops part-way, the last entry says where to pick up.

## Before milestone 1 (2026-11-29)

- Read the brief, everything in `docs/evidence/`, and loop-engineering (`run.sh` in full, the README's routing-state table, the feature inventory for the rest).
- Probed the real tools on the Mac without calling a model: `bd` 1.3.4 (atomic `bd update`, JSON shapes, worktree sharing, which files change on a write), Claude Code 2.1.332 flags (`--max-turns` exists though it is not in `--help`), Codex 0.172.0, agy 1.5.20, `herdr-app`.
- Wrote `docs/ARCHITECTURE.md` and `docs/DECISIONS.md`.
- Next: milestone 1 (config, bd wrapper, state machine, the `forge` state subcommands).

## Milestone 1: config, bd wrapper, state machine, state commands (2026-11-29)

Built:
- `forge.toml` loading and validation (`config.py`): every problem reported with its key path, unknown keys rejected with a "did you mean", the brief's routing defaults, the project facts for prompts.
- The bd driver (`beads.py`): one atomic `bd update` per transition, retries on the single-writer lock, "bd is down" kept apart from "no work".
- The state machine as one table (`states.py`), with the `loop:` / `round:` / `tier:` labels.
- The state commands (`actions.py`, `cli.py`): `forge handoff` (runs the gate; first failure lets the same session fix it, second promotes the tier), `park`, `block` (code checks that the base really fails before filing the broken-main bug), `note`, `discovered`, `decide`, `done`, `tier`, `status`, `config`. Every command has `--json`.
- The event stream, per-bead state files and the wake file (`records.py`); the scrubbed environment (`env.py`); git and gate helpers.
- Test doubles: an in-memory tracker and a fake `bd` binary, with a contract test that runs the same checks against the real `bd` 1.3.4.

Tests: 89 passing (`scripts/check.sh`: ruff format, ruff check, mypy strict, pytest). 8 of them run the real `bd`.

Changed from the first design: the review round is never reset (the old loop reset it to 0 after a decision). `review.max_rounds` counts rounds since the human's last decision instead.

Left: everything from milestone 2 on.

### Milestone 1 review (fresh-context verifier) and fixes

A separate reviewer session read milestone 1 and ran its own probes. Confirmed and fixed, each with a regression test:
- The real `bd` refused every handover of an in-progress bead (see `docs/notes/bd-holder-reassign.md`). Transitions are now guarded and run as the holder.
- `bd` refusals (bad id, invalid value) were retried for 12 s and reported as "busy". They now fail at once; only lock-type failures are retried.
- A session could run the human's commands (`decide`, `done`, `tier`, `--as`). They are refused inside a session.
- `handoff` accepted another bead's branch, and accepted a returned bead with no new commit (burning a review round).
- `forge block` on the broken-main bug itself deadlocked it.
- Setting one key of a `[routing...]` table wiped the other defaults in that table.
- `decide`: "acceptance criteria are wrong" was read as "accept"; accepting a bead with no work was allowed; a refused `--review` left a stray note.
- Config values that would break later (a worktree equal to the primary checkout, zero poll time, and others) are rejected; the session environment blocks more secret-looking names and passes proxy and certificate variables.

Tests after the fixes: 108 passing, 10 of them on the real `bd`.

### Queued: milestone 8 (received 2026-11-29 from the planning session)

After milestones 1-7: `forge route` (manual model overrides and presets, 8a), `forge service` and a re-runnable `forge layout` (8b), Claude Code skills plus `forge skill install` (8c), then `docs/ROADMAP.md`. The full text is in `docs/BRIEF.md` under "How to work", item 8. Routing (milestone 4) is being built with an override layer so that 8a only adds commands.

### Queued: milestone 9 and the parity check (received 2026-11-29 from the planning session)

After milestone 8: thirteen research features (lessons file, tests-first proof, mutation testing for hard beads, spec check before assigning, flaky-test handling, gate on main after each merge, context packs, shared budgets, dry run with cost forecast, `forge inbox`, `forge show`, pause/drain/quiet hours, secret scan), then `docs/PARITY.md` with a test, which also means: the `fw` engine comes back as a profile, `/simplify` stays as a per-tier option (default off), every `LOOP_*` switch gets an equivalent, and `forge status` covers `queue.sh` including `--watch`. The full text is in `docs/BRIEF.md`, items 9 and 10. This replaces the "proposed, not decided" roadmap line of milestone 8.

## Milestone 2: engines, fake engines, dispatcher, watchdog, rate limits, cost records (2026-11-29)

Built:
- Engine adapters behind one interface (`engines/`): Claude Code, Claude Code on the local model (the `ai-study` environment recipe), Codex (`codex exec --json`, and `codex exec review` for a full review) and agy. Each builds the command line, parses its stream into common events, reads structured output and reports or estimates cost. The three stream parsers are built from real session logs on the Mac.
- Per-session confinement (`sandbox.py`): a generated Claude Code settings file (sandbox on, no unsandboxed commands, writes limited to the worktree plus the shared `.git`, `.beads`, `.forge/state` and the uv cache, deny rules for keys and configuration, hooks off) and an allow-listed environment.
- The session runner (`runner.py`): own process group, wall-clock watchdog, INT then KILL, leftover children of the session killed with its group, JSONL log with a header line.
- Rate limits (`ratelimit.py`): a limit reply is recognised on all three engines, its reset time parsed, and it is not counted as a session. One message per limit; the dispatcher waits or uses a configured fallback.
- The dispatcher (`dispatcher.py`, `forge run`): jobs from bead states, coder slots with their own worktrees, work in flight before new work, one cost record and one "Session cost:" note per real session, tier promotion after two sessions without a handoff, parking after three crashes, `run.json`, the event stream, wake on change.
- Fake `claude`, `codex` and `agy` binaries that play a scripted session (and really run the `forge` commands in it), plus stream fixtures including the rate-limit session from the evidence.

Tests: 229 passing in about 45 s (run in parallel).

Not verified here (needs a real session; it is in the smoke test of milestone 7): that Claude Code accepts every key in the generated settings file, that `uv run` works inside its sandbox with the listed writable directories, and the exact rate-limit wording of Codex and agy (their fixtures are written from the documented shapes, not captured).

## Milestone 3: prompts, session brief, structured findings, round-2 rule, judge, precedents (2026-11-29)

Built (developed together with the dispatcher, because it needs prompts to run anything):
- Role prompts for coder, reviewer, judge and classifier: 3.0, 3.6, 2.4 and 0.9 KB (the old CODER.md and REVIEWER.md were 24.5 and 28.3 KB). A test keeps each under 6 KB and checks that every `forge` command a prompt names exists.
- The session brief (`brief.py`): bead, spec, state, round, tier, branch, worktree, base, gate, the confirmed findings to fix, the latest decision, and what happened in the previous session.
- Structured findings (`findings.py`): the schema, the severity policy (only P0 with evidence and a spec line can block), and the round-2 rule in code (a later round may block only on an unfixed earlier finding or on lines the fix changed).
- The judge flow (`review.py`): runs only when something would block; rulings `blocks`, `not_blocking`, `follow_up`, `spec_question`; follow-ups become unassigned beads; only a spec question reaches the human; a failed round promotes the tier; `forge dispute`, `forge findings list`, `forge followup`.
- Precedents (`precedents.py`, `forge precedents`): seeded with ten rules from the evidence; each decision on an escalated bead adds one.

Left for later milestones: tier classification, local-model health in the live loop and usage-based swapping (4); planning, the merge queue and pull requests (5); Telegram, watch, stats, eval and the setup commands (6).

## Milestone 4: tiers, routing, promotion, the local engine (2026-11-29)

Built:
- Tier classification: a bead with no `tier:` label gets one cheap classifier session (Haiku by default) before any coding; the suggestion is written as a label and a note, and a classifier that gives no answer costs one session and the bead gets `standard`.
- The router (`routing.py`): `forge.toml` table, then a manual override file (the commands for it come in milestone 8), then detours that are always said out loud: the local model's PC is down (cloud route, or wait if `local.fallback = "wait"`), a provider is at its limit (fallback or wait), or a provider is nearly full (fallback).
- The local engine in the live loop: endpoint and model check before dispatch (cached for a minute), an optional `connect_command` for the tunnel, its own 3-hour session limit, no dollar budget, cost recorded as local.
- Usage sources ported from `swap.py` (`usage.py`): forge's own sessions, the herdr cache, Codex session files, `agy -p /usage`.
- Promotion: two gate failures, two sessions without a handoff, or a failed review round move a bead up one tier; a test shows a trivial bead leaving the local model after one failed round.
- The `fw` engine (Claude Code on Fireworks, with `fw --check`) and `/simplify` as a per-tier option, both kept from loop-engineering (decisions D37, D38).

Tests: 248 passing.

### Milestones 2-3 review (fresh-context verifier) and fixes

A second reviewer session probed milestones 2 and 3 and confirmed nine bugs. All are fixed, each with a regression test:
- A limit reply from the local model was never waited on (the router skipped the limit check for that route), so a session started on every pass: the old loop's worst bug again, in one corner. Limits now apply to every route.
- An error while building a session (for example a full disk when writing the settings file) stopped `forge run`. The loop now survives any error in a pass, counts failed starts against the bead and parks it after three. A damaged `limits.json` is ignored instead of crashing.
- Follow-up beads could be filed twice if filing failed halfway; they are now saved one by one.
- After a park at the round limit and a plain reassign, the coder's brief did not show the confirmed findings.
- A later-round finding could borrow an earlier finding's id to count as "unfixed" from any file; it must now be in the same file.
- A `follow_up` ruling vanished from the merge-time list when automatic follow-up beads were turned off.
- Uncommitted work in a detached worktree was thrown away when the slot was reused; it now goes to a `forge/rescued-…` branch, and a half-done rebase is aborted and logged.
- Every timeout waited the full grace period (60 s by default) even when the session stopped at once.
- `forge run --once` exited 0 when bd could not be read; it now exits 75.
- Also from its notes: stored findings or rulings are acted on without paying for another session; `decide --review` sets the old findings aside so the review really runs again; time zones such as "(UTC)" are parsed; hitting forge's own turn or budget cap is no longer mistaken for a provider limit.

Reported but left as they are: escalations and round-limit parks do not call the notifier directly (milestone 6 reports every state change from the event stream); the Claude sandbox settings keys and `codex exec review --base … "<prompt>"` could not be checked without a real session (they are in the smoke test).

### Milestone 5, part 1: the merge queue (2026-11-29)

- `mergequeue.py`: one merge at a time; trial merge plus gate in the merge worktree; the base then moves to exactly the tested commit (fast-forward in the primary checkout after the old preconditions, or a ref update for an epic branch). A conflict, or a gate that fails only on the merged tree, sends the bead back as `rebase`. A rebase that leaves the diff unchanged skips review; a changed one is reviewed again in the same round. A branch that changed after review is not merged.
- Merges run in their own thread, so a long gate does not hold up other sessions.

Tests: 271 passing. Still to do in milestone 5: pull-request mode and epic planning.

## Milestone 5: planning, parallel slots, merge queue, pull requests (2026-11-29)

Built, in addition to the merge queue above:
- Pull-request mode (`remote.py`): the pinned GitHub account (`gh auth token --user`, SSH greeting check; `forge run` stops before any session if it is wrong), the allowed remote actions per role as a table checked in code, the PR description (bead line, summary, changes, acceptance criteria) and the review comment (heading with outcome and round, counts and gate, blocking findings, non-blocking findings, evidence table), all passed on stdin. forge pushes, opens the PR, posts the review, force-pushes with lease after a rebase, notices the human's merge, closes the bead and fast-forwards the primary checkout. No session gets a token.
- Planning (`planner.py`, `forge plan`): `forge plan <epic>` queues a planner session (Opus 5.5 at high effort by default) on the epic's own branch. It either keeps the epic as one bead on the hard tier, or commits contracts and returns pieces. `forge plan show`, `approve`, `reject`. Approved pieces become child beads with their own gate, no model review, and the epic branch as base; they run in parallel coder slots and merge into the epic branch through the merge queue. When all are merged, one integration review on the strong route checks the joins, then the epic merges like any bead.
- Parallel coder slots were already in milestone 2; tests here show two beads coded at once and merged one after the other, and a conflict between them resolved by one rebase.

Tests: 304 passing.

Not verified here (in the smoke test): real `gh` output shapes beyond `pr create` printing a URL and `pr view --json number,url,state,mergeable`.
