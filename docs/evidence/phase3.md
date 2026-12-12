# Phase 3 • twenty historical Forge tasks

December 11, 2026

**Keep adaptive routing in observation mode.** Codex finished more tasks. Claude was faster on the 17 tasks both finished. The router picked the better outcome on two of the five cases where it had enough history. Five predictions are too few to establish a reliable advantage.

## Results after independent grading

| Metric | Codex, GPT-6.3 Astra | Claude Code, Sonnet 5.5 |
|---|---:|---:|
| Accepted on first attempt | 18/20 | 15/20 |
| Accepted within two attempts | 19/20 | 17/20 |
| Trivial | 7/7 | 7/7 |
| Standard | 7/7 | 6/7 |
| Hard | 5/6 | 4/6 |
| Fixes | 13/14 | 13/14 |
| Features | 3/3 | 3/3 |
| Refactors | 3/3 | 1/3 |
| Sessions including retries | 21 | 24 |
| Coder seconds | 697.29 | 346.16 |
| Grading seconds including audit | 119.66 | 120.41 |
| Total seconds per acceptance | 43.00 | 27.45 |
| Seconds per acceptance on the same 17 successes | 37.04 | 20.40 |
| Reported dollars per acceptance | Unknown | $0.108 |
| New Ruff diagnostics on initially passing patches | 3 | 6 |

Time per acceptance includes unsuccessful attempts. Grading includes preparing clean copies, running tests and rechecking initial successes. It excludes preparation of the model workspace, queueing, manual investigation, lint and merging. Runs overlapped. These are summed session times, each with its own caching and tool overhead. Claude reported $1.84 in model usage, which is distinct from the subscription bill. Codex supplied no comparable price. The one FreeHand attempt hit its usage limit before any tools ran and contributed no quality result.

Both engines initially passed a task about mixed manual and testable criteria. An additional test showed that both treated “criteria 1 through 3” as entirely manual when only the endpoints were manual. That could suppress a real blocker. Both results were downgraded. The historical fixed version passes the new test. The failed candidates were kept outside the repository. The [memory replay](phase4.md) returns to this failure.

Claude also missed a command classification edge case twice and failed the narrow terminal layout task. Its second layout attempt had an invalid handoff. Both engines needed a second attempt on visual warnings. No human repaired a candidate. The only retry assistance was automatic grading feedback. The lint comparison counts positive differences by diagnostic code and message in changed Python files using the repository's Ruff settings. It measures style and static checks, a limited proxy for maintainability. No scored test failure was attributed to an existing regression suite.

## What the router predicted

The replay follows the [case list](../../scripts/phase3.py) in its declared order. Each decision uses only earlier common cases of the same tier, with Codex as the baseline. Both routes need five prior tasks. The comparison uses actual acceptance per attempt and elapsed time including grading. Unknown Codex cost prevents a dollar comparison. Winner means higher acceptance per attempt, then lower time. This offline replay exercises the scoring function. It does not change production records or simulate provider availability or spending limits.

| Case | Predicted | Observed |
|---|---|---|
| scope | Codex | Claude |
| deferred | Claude | Claude |
| mixed-list | Codex | Claude |
| encoding | Claude | Claude |
| ack | Codex | Claude |

Claude won all five eligible cases. Several earlier refactors favored Codex, so the tier alone did not capture the variation in task difficulty. Collect more examples across projects and task types before changing routing policy.

## Method and limitations

- Each engine received fresh Git archive snapshots of the same historical source and a visible failing test. No Git history, reference solution, hidden tests or original project credentials were included in the snapshot. The benchmark used Forge's engine adapters and a restricted handoff. It did not merge any patch.
- An independent grader copied only allowed edits into a clean snapshot. It checked the handoff, regression suites and hidden tests. The [attempt records](phase3-results.jsonl) include initial checks, retries, missing prices and the separate audit. Claude input includes cache writes from the private usage records.
- All 20 unmodified bases failed, and all 20 historical controls passed their applicable checks. Some historical commits bundled unrelated changes to plan identity, spec files and board display. The reference check alone omits two incompatible original assertions in each affected suite. Generated patches must still pass the complete original regression suite.
- Six tasks initially had only the public task test and existing regression checks. The audit added a separate private behavior check for each and the range test above. Every initial acceptance was regraded from its saved patch. Only the two range failures changed status. The original trial offered no extra retry after the audit. The current harness includes those checks from the start.
- Final review found that the new encoding check originally supplied a literal escape sequence. I replaced it with a malformed UTF-8 byte and regraded both saved patches. Both passed 25/25. The extra verification took 2.75 seconds for Claude and 2.76 seconds for Codex, recorded separately and excluded from the timed comparison.
- The title carried the assigned difficulty, but the original brief header defaulted to standard even on other tiers. Both engines had the same issue. The harness now sets both fields. Difficulty labels are manual and include several closely related tasks from the same commits. These results describe this sample only.
- Both models used low effort and 180-second sessions. Claude used a 16-turn and $1.50 per-session stop. Codex lacks those equivalent stops. These are different models and clients. The workload measures each combination as a whole. Test execution used disposable macOS sandboxed copies with CPython 3.13.

## Reproduction

Run from the repository root with the historical commits available.

```sh
uv run python scripts/phase3.py --report docs/evidence/phase3-results.jsonl
uv run python scripts/phase3.py                 # offline control checks
uv run python scripts/phase3.py --case mixed    # one control
```

Adding `--live` starts signed-in coding sessions and consumes allowance. The default live pair is Codex and Claude. Use `--against freehand` for the original pairing. The runner alternates starting order, stops an engine on quota, timeout or client error, and keeps logs and patches in a private temporary directory. The recorded trial used overlapping batches, so elapsed times will vary.
