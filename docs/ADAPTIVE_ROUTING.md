# Choosing a coder from project history

Forge can compare a tier's configured coder with alternatives you name. Start with a preview. The [phase two trial](evidence/forge-phase2.md) produced no paired live results, so Forge starts with no preferred challenger and imports no benchmark scores.

## Try a preview

Merge these keys into the corresponding tables in `forge.toml`. The example keeps the standard tier's existing coder as the baseline.

```toml
[routing.standard]
coder_candidates = [
  { engine = "claude", model = "claude-haiku-5-5", effort = "medium" },
]

[schedule]
adaptive = "observe"
adaptive_min_tasks = 5
```

Run `forge route show` or `forge route show --json`. The first line for each tier shows the current route. The following lines show the recommendation, sample sizes, time and estimated dollars per acceptance, and reasons for skipping candidates. The JSON includes a per-route `cost_used` flag. A queued job can have extra constraints such as who wrote its tests.

- **observe** is the default. It records advice alongside coder sessions and leaves the existing choice in place.
- **auto** allows Forge to select an eligible alternative. Look for `route_source = "adaptive"` and the `adaptive` object in session records.
- **off** skips comparisons. Removing the candidates for a tier has the same effect there.

No extra coding sessions run to gather samples. With little history, keep the default or try a candidate on comparable tasks using an explicit override such as `forge route set coder.standard claude:claude-haiku-5-5@medium`. Clear it with `forge route clear coder.standard` to resume comparison. Overrides apply to actual work and can consume quota.

To compare [FreeHand](FREEHAND.md), add `{ engine = "freehand", model = "gpt-6.3-astra", effort = "low" }` to the list after setup. FreeHand shares Codex quota. It requires verified prices when dollar caps apply. Keep your spending limits in place.

## How a choice is made

1. Match this project's coder sessions by tier, engine, requested model and effort. Older records use the reported model. Specify the model explicitly for the baseline and every candidate. Local routes are excluded.
2. Use up to 30 recent distinct tasks per route. The minimum is five for each side by default, configurable from 2 to 30. Multiple attempts on one task count toward work, never toward the minimum twice.
3. Credit a review pass to the session that handed off the work. Each task can earn one acceptance per route. Review returns, confirmed blockers at the review limit, failed handoffs at the gate, crashes, timeouts, exhausted session budgets or turns, and recorded stalls count against the route. A repaired gate in the same session waits for review. Pending reviews, gate-only approvals and quota stops alone earn no credit. Older clean exits without a handoff lack a stall event and may be absent.
4. Divide accepted tasks by counted attempts. A route with a lower ratio cannot win. Divide total counted coder time and cost by accepted tasks, including failed attempts on that route. Reviewer time, queue time, merging and later regressions are outside the score.
5. Require a gain of at least 10 percentage points in acceptance rate or 10% in average relative savings. Compare time and dollars with equal weight when both routes have complete estimates. Otherwise compare time alone for that pair. Going from zero to a positive value counts as a 100% loss on that measure. When the baseline has no acceptances, any eligible route with an acceptance qualifies. Rank qualifying routes by acceptance rate, then savings, then list order.

For example, in a simulated preview both routes passed five tasks in five attempts. The candidate took 42 seconds and $0.60 per acceptance against 60 seconds and $1.00. That gives 30% time savings and 40% cost savings, averaging 35%. After one more attempt came back from review, 5/6 lost to 5/5 even though the candidate remained faster and cheaper.

## What still takes priority

Manual choices, quota detours, provider balancing and the first-try ladder take precedence. Rebases and tasks promoted off the cheap first try keep their usual routing. Automatic candidates must pass availability, sandbox, account separation, quota and budget checks. Codex, agy and Fireworks are ineligible as automatic alternatives when a relevant dollar cap applies, including the default coder cap. Their adapters cannot enforce that stop. The usual handoff checks and review still apply.

These comparisons are observational. Tasks can differ in difficulty within a tier, especially when a cheap first try handles easier work. Historical prices are estimates, and a faster unpriced route can still cost more. Check the sample mix before enabling automatic selection.

## Task-specific recommendations

For a queued coding job, Forge first looks for enough prior work with the same tier and work type. The configured route and at least one candidate must each meet the distinct-task minimum. Otherwise Forge falls back to the broader tier history. The remaining rules, including the acceptance floor and budget restrictions, still apply. Generic `forge route show` has no task context and uses tier history. The saved advice records `work_type` and `scope`. See [task planning](DELIVERY.md) for explicit labels.

Run `uv run python scripts/phase3.py --by-type --report docs/evidence/phase3-results.jsonl` to replay the trial. Only one of the five eligible predictions had enough same-type evidence. The other four used tier history. The score stayed at 2/5. This sample gives no evidence for turning on automatic selection by default.
