# Comparing Forge planning workflows

Use this benchmark to compare two Forge commits on five small JavaScript tasks. Run from the Forge checkout with Python 3.13, the visual dependencies and a local Chrome or Chromium installation. Replay needs no account or model. Only replay code from a source you trust.

```sh
uv run --extra visual python -m forge.workflow_benchmark docs/evidence/workflow-dec14
```

To generate new candidates, use a fresh output directory and a signed-in Codex CLI. The example below runs just the course portal. Drop the case flag to run all five. Each arm uses three or four calls per case. A full run can use up to 40 calls against your subscription.

```sh
uv run --extra visual python -m forge.workflow_benchmark .forge/state/pair-01 \
  --live --case portal --baseline 2dc1630 --discovery e8aec9a --model gpt-6.3-astra
```

The manifest pins both Git revisions, the model, the benchmark source hash and case names. With identical settings, repeating the live command skips completed case files and reruns incomplete cases. Each file records the initial function, independent review, final function, grades, planning decisions, tracker state, timings and token counts. A changed contract or a changed result during offline replay raises an error. Preserve the raw files when sharing results.

## What changes between arms

Both arms start together on each case. A separate process imports each Git snapshot's Forge package from a temporary directory. The planner sees that version's Studio planning instructions and bundled spec skill. The task request, JSON response shape, model, low reasoning setting, read-only environment, 120-second per-call timeout, reviewer instructions and one-revision limit stay the same. Each stage gets a fresh session. The models have no project history or expected answers.

The planner can ask for one observation before coding. A simulated tester supplies the same example to either version on request. For the course case it opens a fictional course and expands a folder in Chrome. The other tasks have fixed examples. The tester supplies a representative observation even if it answers only part of the question. Both planners see the option to ask, which may itself encourage investigation.

Forge applies the plan, assigns the tasks and checks readiness in an in-memory tracker. The driver simulates handoff, approval and merge transitions. It records whether a merged experiment still holds its consumer. Discovery records the observation through Forge's verification action. The baseline gets the same information in the implementation brief when requested. The driver normalizes the two versions' final acceptance instructions. A reviewer sees the first function and contract without the answer key. Either a review finding or any failed check triggers one revision with the review and failure count. The driver grades that revision even if the first function passed.

## What the scores mean

The unit is one function, graded against hidden inputs in fresh offline browser contexts. A task passes only if every check passes. The portal includes delayed controls, two navigation layouts, nested folders, three courses, duplicate files, deceptive titles and assessment distractors. Concept extraction uses explicitly labeled slide text. Finance covers two fictional export formats, pending transactions, revisions and rounding. Task ordering and the counter repair are controls for routine work.

- First-pass acceptance counts tasks that pass before review. Final acceptance counts the last attempt, including regressions.
- Working time is measured through the first passing grade. A task that never passes has no working time. A first pass can still regress later.
- Elapsed time includes planning, coding, grading, review and any revision, summed per arm. A pair runs concurrently, so these totals are not additive across arms.
- Rework counts revision calls, including preventive edits requested by the reviewer.
- Token totals include cached prompt tokens and output. They cannot establish the subscription bill. Missing dollar estimates stay unknown.

This is a controlled functional comparison. It does not exercise live Purdue accounts, a production Git merge, default unattended scheduling, a multi-worker project build or subjective UI quality. Repeat each case in fresh folders before drawing conclusions about average performance.
