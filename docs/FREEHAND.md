# FreeHand as a Forge coder

FreeHand is an opt-in experiment for coding tasks on macOS. Existing Forge routes keep their defaults. Start with a small, trusted project whose test command can run offline with system tools. See the [earlier client comparison](evidence/forge-freehand-live.md) for the reason to try it.

The [phase two benchmark](evidence/forge-phase2.md) replays three historical Forge bugs and reports the limits of the live comparison.

## Setup

Forge uses the cached Python runtime from `freehand-ai==0.1.5` through `uvx`. The first command below downloads the pinned package if needed. Run the second only if FreeHand needs a ChatGPT sign-in. Keep login details in the terminal.

```sh
uvx --from freehand-ai==0.1.5 freehand status
uvx --from freehand-ai==0.1.5 freehand login
```

Merge these settings into the existing tables in the project's `forge.toml`. This example covers a subscription trial without dollar estimates. Setting the coder dollar cap to zero affects **all coder routes in this project**. Keep your existing limits and provide rates instead if you need a dollar cap.

```toml
[routing.standard.coder]
engine = "freehand"
model = "gpt-6.3-astra"
effort = "low"

[budget.coder]
max_turns = 12
max_usd = 0

[session]
timeout = "5m"
```

You can also set a temporary override with `forge route set coder.standard freehand-low`. Undo it with `forge route clear coder.standard`. The same budget checks apply. Use `forge stats` to see session time, input, cache hits, output and review decisions by coder engine. A pass or return counts for the session that handed off that revision. Sessions awaiting a decision count toward usage only.

## Limits and fallback

- Positive turn and time limits are required. The worker uses ChatGPT sign-in and runs the pinned runtime offline from the local package cache. Only the runtime contacts the model.
- Any active coder, bead, machine-wide daily or Codex daily dollar limit requires a price table. Set `prices` in `[paths]` to an absolute JSON file path. Include a row keyed by model with positive numeric `input`, `cached_input` and `output` rates in USD per million tokens. Use rates appropriate to your budget. A subscription without explicit rates reports unknown cost. Missing required prices block dispatch.
- Each run takes the smallest applicable remaining allowance. Forge checks usage after each model response, before running its requested commands or accepting a handoff. **One response can exceed the estimate.** When FreeHand or its fallback shares a daily allowance with another job, the dispatcher schedules them one at a time. Other dispatchers can still spend concurrently. The shared ledger counts completed sessions with known costs.
- If FreeHand is unavailable, crashes, or needs to rebase, Forge tries installed sandbox-enabled Codex or Claude Code routes. A configured `[rate_limits.fallback]` coder list sets the order instead. Active dollar limits exclude Codex from automatic FreeHand fallback because its adapter has no per-session dollar stop. Each alternative uses its own normal sandbox and limits. A runtime crash puts that FreeHand model on a ten-minute cooldown. Rate limits follow `[rate_limits]`. FreeHand and Codex share the same account for quota tracking and reviewer selection.
- FreeHand's bash tool, the handoff and trial merge gates, and the tests-first check run under macOS `sandbox-exec` with network denied, a scratch home, and writes restricted to scratch and the working tree. The shell has no access to Git metadata, Forge state, or the model credentials. Keep secrets out of the worktree. Package downloads, Homebrew tools, Git-dependent tests and commands needing access to other worktrees may fail. The gate restriction stays with the task through later rounds. Independent reviewer sessions and other project commands use their usual Forge policies.
- The coder names files in a final handoff message. Forge commits those paths and runs the existing checks before requesting review. Unrelated changes can prevent handoff. A question goes to the usual parked-task flow. Unsupported hosts have no unsandboxed FreeHand mode.

## Integrated smoke test on December 11, 2026

The trial used two fresh copies of a tiny Python project with a deliberately broken sum function. A third copy tested the budget stop. Each used a real Git worktree, a local in-memory tracker, the standard Forge brief and a single live GPT-6.3 Astra coder session at low effort. The task required changing only `total.py`. The existing test checked empty input, mixed signs and repeated elements. Each fix passed both Forge's gate and a separate rerun.

| Run | Engine seconds | Uncached input | Cached input | Output | Calls | Shell commands | Result |
|---|---:|---:|---:|---:|---:|---:|---|
| Initial handoff | 13.9 | 4,190 | 3,072 | 225 | 4 | 3 | Reached review |
| Sandboxed handoff gate | 10.2 | 3,756 | 1,536 | 164 | 3 | 2 | Reached review |
| Synthetic budget | 2.3 | 1,613 | 0 | 47 | 1 | 0 | Stopped before edits |

The budget run assigned every token class a synthetic rate of $1 per million and a $0.00001 cap. The first response brought estimated usage to $0.00166. The worktree stayed clean and HEAD stayed at the starting commit. These figures test enforcement only. Actual subscription cost is unknown.

These small trials establish that a live coder can reach review and that an over-budget response can be stopped. The difference between the two completion times is too small a sample for a performance claim. Fallback and review outcomes used simulated engines in automated tests. A useful next comparison would measure time to acceptance, review returns and regressions on real multi-file changes.


## Multi-file trial

A fourth live session stopped at the ChatGPT usage limit before any tool calls. The dispatcher recorded a provider limit, left the task in coding and scheduled a wait under its default policy. There was no live multi-file result.

An offline replay substituted scripted responses for the model in the same pinned runtime. It added a tag-normalization test and fixed a separate module. Forge verified that the test failed against the original commit, ran the sandboxed gate and moved the task to review. A separate check exercised 500 generated input lists, including Unicode case folding, empty strings and repeated tags. All passed. A scripted reviewer then approved the change. Forge attributed one pass to FreeHand and completed the sandboxed trial gate and local merge in the disposable repository. This tests the integration with a known solution. It cannot predict the quality of a live model's answer.
