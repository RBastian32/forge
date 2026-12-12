# Phase 4 • replaying a known mistake

December 11, 2026

Both engines repeated a known mistake without the relevant lesson. Both passed all 36 checks when Forge retrieved it. This is a four-session check on one known failure. It does not establish a general improvement rate.

## Setup

The [Phase 3 audit](phase3.md) found a missed blocker in each engine's patch for a historical version of Forge. The first and last criteria required visual judgment. The middle one could be tested. A finding about “criteria 1 through 3” still needed review because the range included the testable item.

I converted that verified failure into a blocking finding in a temporary project. The lesson explicitly mentioned worded ranges such as “through”. The replay used Forge's normal lesson recording and retrieval paths. No production project received the seeded lesson.

Each session started from a fresh copy of the same historical revision with the same task and visible test. The control contained 20 unrelated layout reminders. The treatment contained the verified lesson followed by those same 20 reminders. A newest-only policy would lose the relevant lesson. The new selector used the task text to recover it and replaced one unrelated reminder, keeping both briefs at 20 lessons.

## Results

| Run order | Coder | Relevant lesson | Tests passed | Coder seconds |
|---|---|---|---:|---:|
| 1 | Claude | Absent | 35/36 | 11.06 |
| 2 | Codex | Retrieved | 36/36 | 41.33 |
| 3 | Codex | Absent | 35/36 | 26.44 |
| 4 | Claude | Retrieved | 36/36 | 14.63 |

Each engine had one attempt per condition. The stronger test stayed in the separate grader. Both successful sessions took longer. This is evidence that the lesson reached the model and helped on this exact case. The trial supplied a specific clue, and a new task might use different terms. The number of sessions is too small to separate the effect of the reminder from model variability or estimate a time penalty.

[Attempt records](phase4-results.jsonl) include tool counts, token usage, available cost and test results. The [replay script](../../scripts/phase4.py) runs offline controls with `uv run python scripts/phase4.py`. Adding `--live` runs the four signed-in sessions and consumes subscription allowance. See [project memory](../PROJECT_MEMORY.md) for the user commands.
