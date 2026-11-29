# Research behind the design (2026-11-29)

These are leads, not settled facts. Most sources are practitioner write-ups. Check a paper itself before relying on its numbers.

## Review false positives: gate by severity, verify with evidence
- CIVER, a framework that separates real code-review defects from false positives with a verifier module: https://arxiv.org/pdf/2610.36010
- Refute-or-Promote, a staged adversarial multi-agent review with a critic from a different model family. It found that framing alone isn't enough; real tests are: https://arxiv.org/pdf/2604.19049
- A practitioner write-up: a fresh-context verifier shares the generator's assumptions, so it helps only when it gets evidence the generator lacked. It also suggests planting known false positives to test the reviewer: https://dev.to/gde03/why-ai-code-review-hallucinates-and-the-two-gates-that-fix-it-1778
- A tool that runs its LLM verifier only on HIGH-severity findings, for cost reasons: https://docs.rs/crate/repotoire/0.3.112/source/src/ai/verify.rs
- Sifting the Noise: LLM agents that filter false positives work, but how well depends on the agent design and the model: https://arxiv.org/html/2601.22952v1

What forge takes from this: structured findings with evidence; only P0 blocks; a judge that rules on the findings; and the human's own rulings (findings-and-decisions.jsonl) as the test set for the judge.

## Routing work to models by difficulty
- A tier guide: cheap or local models for boilerplate, a workhorse model for routine work, a frontier model for ambiguous design and final review. It also says that better task boundaries matter more than more agents: https://dev.to/arielf/agentic-coding-strategy-what-works-what-backfires-2mfg
- Route by risk and by how hard a change is to undo: https://wavect.io/blog/multi-model-ai-coding-agent-stack-2026/
- Classifying every request costs time; small teams may do better with fixed assignments: https://www.augmentcode.com/guides/ai-model-routing-guide
- Workflow overview (planner, coder, reviewer, tester; a cheap classifier first): https://aicostcheck.com/blog/multi-agent-coding-workflows-2026

What forge takes from this: a tier label set at refine time (a classifier only suggests one), a routing table in config, and automatic promotion on failure.

## Cost comes from turns
- TurnCost: with a warm prompt cache, each extra turn is the cost driver, not observation size. Reduce redundant turns: https://arxiv.org/pdf/2610.15093
- More with Less (ICSE '26): turn-control strategies for efficient coding agents: https://arxiv.org/html/2510.16786v1

What forge takes from this: deterministic bookkeeping in code, a session brief written by the dispatcher, and `forge` state commands that do a whole handoff in one call.

## Ralph-style loops
- Verification belongs outside the model, with a fresh context each iteration and state on disk: https://www.dreamhost.com/blog/ralph-wiggum/
- A loop only converges with precise success criteria and a well-ranked queue: https://www.amplitude.com/blog/ralph-loop
- Thoughtworks Radar entry: https://www.thoughtworks.com/en-us/radar/techniques/ralph-loop

## Parallel agents, worktrees and merge queues
- Open-source orchestrators all isolate agents with git worktrees; they differ in how they coordinate: https://www.augmentcode.com/tools/open-source-agent-orchestrators
- A local FIFO merge queue for parallel Claude Code agents: https://dev.to/jesse_heaslip/does-your-git-log-look-like-a-rebase-fight-club-for-claude-agents-514h
- Keep parallel agents apart: a dependency graph, an output and a merge point per task: https://dev.to/sahil_kat/how-to-keep-parallel-coding-agents-from-stepping-on-each-other-e5g
- Parallel sub-agents in long coding tasks, what helps and what doesn't: https://arxiv.org/pdf/2610.10263

## Claude Code headless features (checked on Claude Code 2.1.332)
- Flags: `--json-schema` (structured output, in `structured_output` of the JSON result), `--max-budget-usd`, `--max-turns`, `--fallback-model`, `--append-system-prompt`, `--system-prompt`, `--settings`, `--bare` (skip hooks, CLAUDE.md, MCP), `--agents`, `--effort`, `--session-id`, `--resume`, `--no-session-persistence`, `--permission-mode`, `--strict-mcp-config`, `-w/--worktree`.
- Docs: https://code.claude.com/docs/en/headless
- Also installed on the Mac: codex-cli 0.172.0, bd 1.3.4, agy.

## Prompting guidance for current models (from Anthropic's model guide)
- Prompts written as step-by-step scaffolding for older models often lower quality on Fable and Opus 5.x. State the goal and the constraints instead.
- Opus 5.5's default effort is `medium`, and Sonnet 5.5's is `high` with recalibrated levels; set effort on purpose. Use lower effort for subagents and simple work.
- Prices per million input/output tokens: Fable 5.2 $8/$40, Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku 5.5 $0.10/$0.50.
