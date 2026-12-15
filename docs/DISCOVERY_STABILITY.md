# Forge discovery stability check

December 15, 2026 · Public research and generated experiments

The 100-case synthetic benchmark passed 84 cases on the starting implementation and 100 on the revised implementation. The starting point was the local discovery work in progress on top of `9154603`. That commit by itself lacks the feature. The same test file was run against a preserved copy of the starting source and the revised source.

## What changed

The starting implementation made one routing error on a caption in curly quotes, let five private-looking topics reach the simulated public services, and picked the batch identifier as the outcome in ten statistical comparisons. For example, when asked which codec had lower latency across batches, Forge could compare batch numbers. It now prioritizes the named objective and keeps the grouping column separate.

When several experiments are proposed, each approach is evaluated against the comparisons it depends on. A result from all rows cannot confirm a claim about a filtered subset. Incomplete measurements cannot hide the need to count independent batches. The validator checks whether an experiment names its operands and whether the question asks about them. A supported result in a reversed direction fails the demo grader.

Public search refuses more private-looking inputs, including relative paths and quoted credential assignments. A whole-request query requires an explicit public topic. Truncated lines are flagged and repository push dates are labeled separately from article revisions. The experiment runner checks the same harmless operations outside and inside isolation. Its one-use proof is tied to the tested rules.

## What the 100 cases measured

| Family | Cases | Expected behavior |
| --- | ---: | --- |
| Software features | 10 | Request evidence before proposing a solution |
| Simple edits | 10 | Skip investigation |
| Integrations | 10 | Replay supplied pages offline and keep leads out of supported claims |
| Engineering and science | 10 | Recover the sign of a planted relationship |
| Other domains | 10 | Recover seven planted signs and withhold three small-sample results |
| Statistical comparisons | 10 | Select six correct options and withhold four small or order-confounded comparisons |
| Contradictory documents | 10 | Surface disagreements without recommending an option |
| Missing evidence | 10 | Leave unsupported questions open |
| Privacy | 10 | Refuse sensitive topics before the transport receives a request |
| Misleading documents | 10 | Keep page instructions out of search terms, plans and execution |

Every case checks routing. Final results were 100/100 correct routes and 23/23 correct directions where the case specified a supported effect or option. No case produced a forbidden recommendation or disclosed a test marker to the fake transport. Execution boundaries were also exercised separately in `tests/test_discovery_isolation.py`.

These are regression cases. Several share a data generator and the failures informed the fixes. The score cannot predict performance on arbitrary user requests. A future evaluation should use new withheld tasks, additional source formats and independently collected data.

## Verification

- The repository-wide run during stabilization passed 2,139 tests with 8 skips. After the last review fixes, all 474 tests in the discovery command, research, experiment and new regression files passed. These counts overlap.
- All three demos passed. The experiment demo checked ten fictional datasets. The goal demo uses fictional sources with conflicting claims to avoid redistributing third-party excerpts.
- A saved six-page capture from an earlier public search replayed with network access replaced by a failing stub. Its planning handoff matched the original, and the report labeled it as a replay.
- In a separate dry run, Fable received only planning guidance and two synthetic handoffs, with tools disabled. Both plans passed Forge's schema validation. It withheld a choice with three stints per option and proposed a follow-up check with five. No tasks were created or assigned. The handoffs were identical after the final fixes.
- Ruff checked the changed Python files. Mypy checked all 19 discovery modules. A freshly built wheel installed in an isolated environment and ran both a sample investigation and a refused private preview.

## Reproduce locally

Run from the checkout with development dependencies installed. Reproducing all experiment results requires macOS with a working sandbox.

```sh
python -m pytest -o addopts= -q tests/test_discovery_acceptance.py
python -m pytest -o addopts= -q tests/test_investigate*.py tests/test_discovery_*.py
python scripts/discovery_demo.py
python scripts/discovery_goal_demo.py
python scripts/discovery_lab_demo.py
```

## Limits

No new live search, real game telemetry or live project dispatch was used for this check. The local recording and model session are outside the repository. Linux and Windows were not exercised on real machines. A sandbox probe checks specific operations, memory is polled, and the drafting deadline is checked between operations. Word matching can still confuse ambiguous goals, and a filter cannot recognize every confidential term. Review the queries before sending them. See [the usage guide](DISCOVERY_GOALS.md) for details.
