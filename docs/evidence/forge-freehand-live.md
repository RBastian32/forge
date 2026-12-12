# Forge live coding trial • December 11, 2026

**Recommendation.** Start with FreeHand as an optional sandboxed coder using the standard Forge prompt. This pairing finished 13.4% sooner than standard Codex and reported 23.8% fewer uncached input tokens in this sample. Keep the default route unchanged until a trial covers real repositories and whole-feature delivery. For users of the existing Codex engine, the minimal prompt is a low-effort way to reduce input usage.

[Session results](forge-freehand-results.csv) · [Task contracts and assertions](forge-freehand-tasks.json)

## Six tasks per configuration

| Client and prompt | Total seconds | Median seconds | Input tokens | Cached | Uncached | Output | Hidden checks | Generated checks |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Codex, standard | 135.16 | 22.44 | 312,087 | 279,040 | 33,047 | 3,565 | 36/36 | 6,000/6,000 |
| Codex, minimal | 134.96 | 22.78 | 254,884 | 226,304 | 28,580 | 3,538 | 36/36 | 6,000/6,000 |
| FreeHand, standard | 117.00 | 18.89 | 43,222 | 18,048 | 25,174 | 3,457 | 36/36 | 6,000/6,000 |
| FreeHand, minimal | 116.30 | 18.60 | 31,325 | 0 | 31,325 | 3,613 | 36/36 | 6,000/6,000 |

All runs left the supplied checks unchanged. Each configuration passed all 12 visible checks.

## Where the savings came from

- **Client time.** FreeHand with the shorter prompt finished in 116.30 seconds versus 135.16 for standard Codex. That saved 18.86 seconds across six tasks. It finished sooner on each of the six, including when compared with the shorter Codex prompt.
- **Prompt time.** Within Codex, shortening the prompt saved 0.20 seconds across six tasks. It reduced uncached input from 33,047 to 28,580 tokens. Three fewer shell calls also reduced how often context was sent.
- **Cache effects.** Standard Codex recorded 279,040 of 312,087 input tokens as cached. FreeHand with the shorter prompt recorded 31,325 input tokens and no cache hits. The apparent 90.0% input reduction falls to 5.2% when comparing uncached input alone. Against minimal Codex, minimal FreeHand used 9.6% more uncached input. These figures cannot establish a dollar saving.

- **Control run.** FreeHand with standard Forge instructions took 117.00 seconds, just 0.70 seconds longer than FreeHand with the shorter prompt. It used the fewest uncached input tokens of all four configurations. FreeHand recorded cache hits in this later batch and none in the earlier minimal batch. Repeat in alternating order before attributing the difference to prompt style.

## Seconds per task

| Task | Codex standard | Codex minimal | FreeHand standard | FreeHand minimal |
|---|---:|---:|---:|---:|
| windows | 21.34 | 21.44 | 19.07 | 18.23 |
| spend | 19.14 | 19.07 | 17.18 | 16.09 |
| plan | 23.54 | 24.11 | 18.70 | 18.77 |
| policy | 24.59 | 25.46 | 18.42 | 20.94 |
| retry | 25.35 | 24.46 | 22.34 | 23.85 |
| pricing | 21.20 | 20.42 | 21.29 | 18.42 |

## A difference the correctness tests missed

I timed the produced functions separately on a 1,500-component path matched against an identical literal pattern. After one warmup, the median of five calls took 0.36 ms for the minimal Codex solution, 87.00 ms for standard Codex, 85.42 ms for standard FreeHand and 85.66 ms for minimal FreeHand. The fast implementation walked the path once on this input. The others updated a table for every pattern component. All four satisfied the contract. This single example shows why a feature that depends on speed needs a performance check before acceptance. It does not establish which client writes faster code in general.

## How the trial worked

The trial used Forge commit `502e6f0`, Codex CLI 0.177.1, FreeHand 0.1.5, and GPT-6.3 Astra at low effort through the signed-in ChatGPT accounts on an Apple M2 Mac. The command line clients ran against the same six standalone Python 3.9 tasks with standard library dependencies only. Each client received the standard and minimal prompts built by Forge. This controls for prompt length when comparing the two clients.

Each task started in a fresh directory with a stub, two visible checks in a file designated as locked by the brief, and a contract. Trial instructions limited changes to app.py and excluded Git, network use, subagents, tracker updates, commits and Forge handoffs. Codex used Forge's lean settings in a workspace sandbox. FreeHand used an external macOS shell sandbox with network access denied, writes limited to the task folder and user files excluded. The test runner scored a fresh copy of each answer after the agent finished.

Codex alternated which prompt ran first. FreeHand ran the minimal set first and the standard set in reverse task order. The two clients overlapped briefly on different tasks. A local fallback model download was stopped after sign-in, so the batches did not all have identical background load. Each cell has one run per task. Timing includes client startup, generation and tool calls, and excludes independent grading. The runs were not randomized across the whole experiment, so caching, service load and order effects remain possible. A noisy setup run in which the shell sandbox interfered with command output, and one interrupted attempt in that same configuration, were discarded. The sandbox was corrected to pass output through a pipe before starting the scored FreeHand runs.

| Task in the data | Contract | Examples of independent checks |
|---|---|---|
| windows | Subtract half-open interval unions | Overlaps, negative bounds, large endpoints, input preservation |
| spend | Aggregate exact costs from updated sessions | Filter after deduplication, missing prices, rounding half up |
| plan | Find the first ready wave of a dependency graph | Missing prerequisites, cycles, completed jobs, long chains |
| policy | Match ordered wildcard path rules | Repeated wildcards, literal punctuation, deep paths |
| retry | Schedule prioritized jobs on multiple workers | Simultaneous completion, duplicate edges, long durations |
| pricing | Allocate integer cents under caps | Ties, repeated redistribution, weights above floating-point precision |

There were two visible and six prewritten hidden assertions per task. I added 1,000 seeded comparisons per task after examining the early results, using the same cases across all four configurations. They used alternate calculations, including set subtraction on a bounded integer grid, a clock-tick scheduler, and exact rational allocation. These generated cases increase coverage within the six contracts. They are not 6,000 independent development tasks. The code-speed measurements are additional exploratory checks.

The task file includes the original contracts and assertion expressions. Prompt hashes refer to Forge’s rendered briefs with the trial override. The CSV lists every scored session in completion order, including the SHA-256 of the produced file. Input token counts come from each client's usage record. Uncached input is reported input minus cached input. Clients may differ in accounting. Subscription usage did not give comparable dollar charges. A reported zero cost is not evidence that a run was free.

## Scope of the decision

This trial measures the coding step with a written specification. It leaves integration with the tracker, real handoffs, tester independence, reviews, multi-file changes, recovery after a failed gate, user-facing design and production isolation untested. Keep existing Forge controls and use an explicit opt-in for future trials. Before changing the default, replay real historical issues from clean starting commits, alternate the client order, repeat each pairing, and grade the resulting changes through the normal review and merge process. Measure time to an accepted feature and provider usage for that whole process.
