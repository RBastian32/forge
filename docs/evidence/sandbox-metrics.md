# Measurements from the sandbox loop (2026-11-29)

Source: the `~/projects/sandbox` project on the Mac, which runs the loop-engineering harness. The coder (Ralph) ran mostly on Claude Code with `claude-sonnet-5-5`, and at times on `claude-opus-5-5`, local Qwen (`qwen3.6:27b`, `qwen3-coder:30b`) and agy. The reviewer (Alice) ran on agy (`gemini-4-neon-medium`/`-high`) and Codex (`codex exec review`). All the data was read without changes: the session logs in `/tmp/sandbox-ralph-sessions` (775 files) and `bd show` for every bead that isn't an event (77).

## Rate limits

- 223 of the 775 coder session logs have 7 lines. The `result` event has `is_error: true` and the text "You've hit your 5-hour limit · resets <time>". A `rate_limit_event` with `status: "rejected"` and `resetsAt` (epoch seconds) comes just before it. Copy: `rate-limit-session.jsonl` (with personal hook output removed).
- run.sh treats such a session as normal. It waits 30 s, starts another one and writes `Session cost: Ralph, cc/claude-sonnet-5-5, $0.00 est., 0m01s wall, 1 turns` to the bead each time. Bead `sbx-6ja.62` has 134 of these notes, `sbx-6ja.34` has 46 and `sbx-6ja.18` has 37.

## Review rounds (54 beads that had coder work)

| Review rounds | Beads | Coder cost total | Average coder cost per bead |
|---|---|---|---|
| 1 | 19 | $18.25 | $0.96 |
| 2 | 34 | $106.37 | $3.13 |
| 3 | 1 | $32.11 | $32.11 |

- Coder cost total: $156.73 (estimates from Claude Code; agy and Codex sessions report no cost, so the reviewer's cost is missing).
- 21 beads were escalated to the human.
- 163 "Review round N failed" findings: 104 in round 1, 59 in round 2 or later.
- 38 "Decision from <human>" notes. In about 20 of them the human accepted the work as it was ("accept as is", "no further code changes", "non-blocking").
- Typical blocking findings are edge cases outside the spec's normal use: a 24×12 or 21×16 canvas, a `000000` colour override, 0–3 FPS frame rates, a feed field that is missing or empty. Most round-2 findings are new problems, not round-1 problems that weren't fixed. Example: `sbx-6ja.50` failed round 1 on 4 findings and round 2 on 5 more, mostly new canvas sizes.
- All the findings and decisions are in `findings-and-decisions.jsonl` (kinds: `finding`, `nonblocking`, `escalation`, `decision`, `bead_summary`).

## Local models

Three beads were coded partly on local Qwen (M2 firmware, host transport, send-test animations): `sbx-6ja.13` (10 failed findings, 2 rounds), `sbx-6ja.12` (14 failed findings, 3 rounds) and `sbx-6ja.15` (3 failed findings, 2 rounds).

## Turns and tools (all coder logs)

- Typical real session: 15–33 turns, 0.4–1.8 M cache-read tokens, 4–31 k output tokens, $0.5–$3.0.
- Tool calls: Bash 3,308, Read 378, Agent 354, Skill 103, Edit 61, Write 39.
- First word of Bash commands: `cd` 1,394, `git` 717, `bd` 324, `cat` 183, `python3` 138.
- `/simplify` starts 4 review subagents per coder session. A session then ends with several `result` events, one per subagent that reports back ("The reuse review is back… Three review agents are still running").

## Prompt sizes

`CODER.md` 24.5 KB, `REVIEWER.md` 28.3 KB, `project.md` 5.3 KB, `CLAUDE.md` 6.5 KB. A `SessionStart` hook also runs `bd prime`.

## Method

The numbers come from regexes over `bd show` output with whitespace collapsed (`Session cost: (\w+), [^,]+, \$([\d.]+) est`, `Review round (\d) started`, `Review round \d failed`, `Escalated to`, `Decision from`) and from `jq` over the stream-json logs (`select(.type=="result")`, tool_use names, the first word of Bash `command`).
