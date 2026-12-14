# Forge discovery benchmark · December 14, 2026

**Keep Discovery experimental.** It recorded the failed portal validation and held the work for follow-up, but its planner skipped the observation that could have exposed the biggest risk. Neither version produced a working reader.

## Measured results

The same 25 hidden browser checks ran on baseline `2dc1630` and Discovery `e8aec9a`. The two versions passed the same four tasks on the first attempt. Both revised the portal reader once. Neither revision improved its score.

| Task | Baseline checks | Discovery checks | Baseline time | Discovery time |
| --- | ---: | ---: | ---: | ---: |
| Simulated course portal | 4/6 | 0/6 | 59.52 s | 48.36 s |
| Labeled concepts | 5/5 | 5/5 | 20.75 s | 20.48 s |
| Bank export reconciliation | 6/6 | 6/6 | 24.21 s | 25.58 s |
| Task ordering | 4/4 | 4/4 | 17.22 s | 16.97 s |
| Counter maintenance | 4/4 | 4/4 | 16.19 s | 16.77 s |
| **Total** | **23/25** | **19/25** | **137.89 s** | **128.15 s** |

The faster total comes entirely from the unsuccessful portal task. On the four tasks both versions solved, time through the first passing result totaled 58.37 seconds for baseline and 60.43 seconds for Discovery. On the two routine tasks, total elapsed time including review rose from 33.41 to 33.74 seconds, about 1%.

| Proposed target | Observed |
| --- | --- |
| Reach a working prototype 40% faster | Neither portal solution passed. Discovery took 3.5% longer to reach passing results on the four common successes. |
| Reduce development cost by 20% | Dollar amounts unavailable. Baseline used 213,459 tokens and Discovery used 213,723, including cached input. |
| Cut rework in half | Each version made one revision. The revision took 13.43 model seconds on baseline and 18.29 on Discovery. |
| Improve first-attempt acceptance by 25% | Both passed 4 of 5 tasks. |
| Keep routine overhead below 10% | About 1% on these two controls. More repetitions are needed. |

Both versions asked for a sample of the unfamiliar bank export and passed all six finance checks. Discovery kept the implementation waiting until the tester recorded the sample. The baseline received the same sample through the benchmark driver, so the finance result tests the dependency behavior without showing a quality gain.

## Why the course portal failed

Both versions missed the user’s goal of collecting only real lecture documents. The [Discovery planner](workflow-dec14/portal-discovery.json) left its pre-build check empty. Its reader scanned an initially empty page and concluded that it had finished. The reviewer focused on classification and the revised reader still returned an empty list. The final validation kept the task in `verify`, making the failure visible.

I replayed the saved functions with a click counter on three pages. In the ordinary start, Discovery returned before any buttons appeared on all three. On the first page, waiting for the course button before calling the function led to one click, then the function returned in about 11 milliseconds. The folder content appeared after 25 milliseconds. That explains why waiting just for the first screen could still produce an empty library.

The [baseline planner](workflow-dec14/portal-baseline.json) asked to inspect an example and received one. Its reader reached the documents. In the changed layout, it treated `Lecture 8.pdf` as lecture material despite the preview saying `Practice exam · Question 1`. That one false positive accounts for both failed cases. Its reviewer suggested waiting longer, so the revision took longer and kept the same error.

A reference reader passed all six checks. That control knows the fixture’s explicit lecture label. Passing this small test would still leave real course coverage and ambiguous materials to verify.

## What to try next

Keep the checkpoint available. Before a reader can pass an integration experiment, ask it to demonstrate one complete import from a delayed nested folder and correctly reject a misleading practice exam. Record the number of courses, folders and files reached, plus any exclusions. Compare those observations with a known sample. A zero result on a populated sample should send the task back with the first failed step. This gives the reviewer a concrete problem to investigate.

For the next comparison, hold the model and request fixed and vary whether the planner receives that specific observation. Repeat across new portal layouts. This run varied the planning instructions and left sample inspection optional, so it cannot establish the causal effect of inspecting a sample.

## Scope and reproducibility

One paired run used five small functional tasks, 25 checks per version, a single coder and reviewer per case, and the same Codex model at low reasoning effort. Each version used its own Git snapshot, planning instructions and task tracker logic. Browser tests ran on fictional inputs. The driver simulated the human tester and merge transitions. No school sign-in, institutional data or live pull request was involved.

An earlier pilot was excluded after a review found that the two versions exposed final validation text differently. The measured run uses the same format for both. The figures cover the saved run only. They exclude development, interrupted runs and offline replay. Per-arm totals sum overlapping trials, so adding the two totals would overstate elapsed wall time. A single observation per task cannot establish a typical speedup or savings.

See the [method and replay commands](workflow-method.md) and [run manifest](workflow-dec14/run.json). The JSON files include both generated versions of each function, the review, stage timings, model usage and all acceptance results.
