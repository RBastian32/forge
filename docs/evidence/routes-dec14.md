# Which tasks should go to Claude?

For routine implementation, Sonnet with Codex review finished all eight trials. For the simulated course portal, only Codex with Sonnet review passed both runs. The Codex drafts already passed before review. The most useful change for this workload was who wrote the first version.

## Results on December 14, 2026

Five small JavaScript tasks ran twice. A task passes when every hidden functional check passes. Each pairing gets one revision if the reviewer flags a problem or a check fails.

| Coder → reviewer | First drafts passed | Revisions | Final passes | Checks passed | Total model time | Claude tokens | Codex tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Sonnet → Codex | 7/10 | 3 | 8/10 | 45/50 | 155.94 s | 29,210 | 129,490 |
| Codex → Sonnet | 10/10 | 2 | 10/10 | 50/50 | 162.60 s | 16,565 | 156,207 |
| Sonnet → Sonnet | 7/10 | 3 | 8/10 | 44/50 | 153.18 s | 48,323 | 0 |

Each combination passed all 38 non-portal checks after revisions. Sonnet with Sonnet review used 60.76 seconds on those eight tasks, compared with 79.71 for Sonnet with Codex review and 86.43 for Codex with Sonnet review. Claude-only review warrants further testing on low-risk tasks with strong automated checks. Both reviewers missed the assessment error in the first Sonnet concept extractor. Hidden checks prompted the successful repairs.

### What happened on the portal

| Run | Sonnet draft | After Codex review | After Sonnet review | Codex draft | After Sonnet review of Codex |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 5/6 | 3/6 | 3/6 | 6/6 | 6/6 |
| 2 | 4/6 | 4/6 | 3/6 | 6/6 | 6/6 |

Three of four Sonnet revisions lost previously passing checks. Both runs struggled with misleading filenames and a changed layout. The [first draft](routes-dec14/portal-1/claude-draft.json) and [Codex-guided revision](routes-dec14/portal-1/claude-codex-repair.json) illustrate why a review alone is insufficient. Keep the original when a revision loses coverage and investigate before accepting either. The benchmark deliberately grades the last attempt so these regressions stay visible.

## Reading the numbers

- These runs used the [workflow fixtures](workflow-method.md), a fixed discovery step and a simulated tracker. Every coder saw a representative example. Both reviewers evaluated the same Sonnet draft in independent sessions. The reviewer sees the contract and the code. The original coder gets the review and number of failing checks.
- We ran 58 distinct CLI sessions, 36 on Claude and 22 on Codex. Models were Claude Sonnet 5.5 and GPT-6.3 Astra at low effort. Claude reported the model name. The Codex CLI was passed the explicit model flag. Neither Opus nor multi-file repository work was tested. Routine test fixtures cover task ordering, concept extraction, a bank export and a counter repair. The portal is fictional and uses no school data.
- Each row includes the full draft, review and repair time. The two Sonnet-coder rows count their shared draft independently. Two trials can run concurrently. Model time excludes browser grading. Token totals include cached input. CLI context sizes and pricing differ. These figures cannot establish subscription consumption percentages or money saved.
- Scores measure functional behavior. Four generated functions exceeded the requested 2,500-character guideline. The shared grader does not score length. Two repetitions on the same examples provide limited evidence about other projects. The implicit order was fixed, and timing may include provider load and caching effects.
- The initial run regenerated the sample and grade for each pairing. We recovered the sample from the fixture, verified it against each saved prompt digest, then reproduced all 30 outcomes offline with a single observation per trial and one grade per distinct function. The current runner freezes both from the start. New live runs also reject incomplete provider streams and missing prompt usage. The original records contain positive token counts. Raw streams were temporary.

## Reproduce

[Full results and per-call metrics](routes-dec14/report.json) include the first and final grade for each check. Use Python 3.13, the visual dependencies and local Chrome or Chromium. Run only trusted fixtures. Replay launches a disposable browser and makes no model calls.

```sh
uv run --extra visual python -m forge.route_benchmark docs/evidence/routes-dec14
```

A new live trial requires signed-in Claude and Codex CLIs. Use a fresh directory. Each task and repetition costs five to eight calls. The full default run uses 50 to 80 calls. An interrupted run can resume from the same folder with the same command and matching inputs. Only use `--live` when you intend to consume quota.

```sh
uv run --extra visual python -m forge.route_benchmark .forge/state/portal-pilot --live --cases portal --repeats 2
```

## Project configuration

Merge the [Claude-first settings](../claude-first.toml) into the corresponding project tables. Keep one copy of each table. Check the role assignments with `forge config check`, `forge config roles` and `forge route`. Existing manual overrides take priority. The profile disables automatic balancing, cross-check reassignment and the cheaper first attempt. A rate limit waits for reset. This can hold a queue even when another provider has capacity.

The profile assigns Sonnet to routine work and tests, Opus to planning and hard coding, and Codex to review, judging and integration checks. It does not infer which tasks involve a portal. Use a scoped manual route change for a controlled trial. The Results & lessons drawer groups resolved coding attempts by model, effort, tier and work type. Usage includes retries and cache reads. Incomplete histories show usage as unavailable.
