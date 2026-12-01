# Questions for you

Design questions that came up while you were away. Each has the answer I assumed, so nothing is blocked; change the setting named if you decide otherwise. Questions 1 to 3 are the three places where forge does not keep a loop-engineering behaviour as it was (see `docs/PARITY.md`).

## 1. Should an under-specified bead be refused, or only flagged?

Milestone 9 asks for a spec check before a bead can be assigned: numbered acceptance criteria, a tier and the supported ranges. `bd update --assignee` cannot be stopped by forge, so the check sits in two places: `forge assign <bead>` refuses, and the dispatcher does not start a new bead that fails the check; it parks it with what is missing and tells you.

**Assumed:** `[spec] check = "require"`. A missing tier does not fail the check on its own, because the classifier suggests one. A `tier:trivial` bead does not need a supported range (the first real run parked "Add a VERSION constant" for lacking one, which helps nobody); it still needs a description and numbered criteria.

**The cost:** beads that were assigned the old way with a loose spec will be parked once, with the list of what to add. Beads already in progress are not checked. If that is too strict for a project, set `[spec] check = "warn"` (the bead runs and carries a note) or `"off"`.

## 2. The local model: fall back to the cloud, and no opt-in file?

`ralph-auto` never fell back to Claude when the PC was off ("so your Claude limit is safe"), and `ralph local` needed `~/.ralph-local-enabled` to exist.

**Assumed:** `[local] fallback = "cloud"`: when the PC is unreachable, a trivial bead runs on the standard coder route, and forge says so once (log and Telegram). And no opt-in file: the routing table says that trivial beads use the local model.

**Why:** promotion already bounds what a trivial bead can cost (one failed gate pair or one failed round moves it up a tier), and a queue that silently stands still while the PC is off was the larger problem in the evidence. **To get the old behaviour:** `[local] fallback = "wait"`. **To not use the local model at all:** set `[routing.trivial.coder]` to another engine.

## 3. Should forge keep coder and reviewer on different providers automatically?

`swap.py auto` moved a role when both roles ended up on one provider and another healthy provider existed.

**Answered (2026-11-30): yes.** `[schedule] cross_check = true` (the default) keeps the reviewer and the judge off the provider that wrote the code whenever another provider has room. The first answer here was "no"; the 20-pair test and the research on judges of their own family's code changed it. See question 14.

## 4. Mutation testing is off until you turn it on

It is built (`[mutation]`, for `tier:hard` beads, surviving mutants become non-blocking findings before the merge), but it needs `mutmut` in the project and can take many minutes per bead.

**Assumed:** `[mutation] enabled = false`. To use it in a project: `uv add --dev mutmut`, then `enabled = true`. The parser for mutmut's output was written from its documented formats, not from a captured run; the first real run will show whether it reads your mutmut version correctly.

## 5. The tests-first proof warns; it does not refuse

forge checks at handoff that a bead's new or changed test files fail on the base commit. Some beads legitimately have no such tests (documentation, a refactor with existing coverage).

**Assumed:** `[tests] first = "warn"`: the result goes into the handoff note and the reviewer's brief ("its new tests already pass on the base commit"). `"require"` refuses the handoff when the tests pass on the base or when there are none.

## 6. The broken-main bug is assigned to the coder

When the base branch fails the gate, forge files one `broken-main` bug at priority 0.

**Assumed:** it is assigned to the coder, so it is fixed without waiting for you, and you get a message with sound. If you would rather look first, reassign it; a setting for the default assignee is easy to add.

## 7. `forge decide` adds your words to the precedents as they are

The first design asked a cheap model to compress a decision into a rule. That made a human command slow and dependent on a model.

**Assumed:** the decision text itself (cut at a sentence end) becomes the precedent, or the `--rule "<text>"` you give. The file is plain Markdown (`.forge/precedents.md`); reword or delete lines whenever you like.

## 8. Budgets count only what has a known price

A session whose cost is unknown (Codex and agy report no price, and forge has no price for an unlisted model) is written to the ledger as $0 and marked `known: false`. So the caps in `[spend]` protect the accounts that report cost (Claude, Fireworks) and do nothing for the others; for those the usage windows (`[rate_limits]`) are the protection. Two more limits of the budget: the route is chosen first and the cap applied to it, so a capped provider makes the job wait even when a fallback could run it; and with several coder slots a cap can be passed by the sessions already running, because a session is counted when it ends.

**Assumed:** that is acceptable for a first version, and said in `forge spend`. **If not:** add the missing prices to `src/forge/data/prices.json` (Codex and Gemini per-token prices would turn their token counts into estimates).

## 9. One thing I could not decide from here: the `flash` shortcut

The feature inventory lists `flash` among `swap.py`'s shortcuts, but the `swap.py` on the Mac has none, and I do not know the agy model id it should mean. `forge route set` has `gemini` (agy's default model) and accepts `agy:<model>@<effort>` for anything else. Tell me the model id if you want the shortcut.

## 10. Sessions do not get your MCP connectors

Found in the first real run (2026-11-29): a Claude Code session started by forge listed the claude.ai connectors of your account among its tools (Google Drive, Docs, Sheets, Slides), and the tools that message other sessions, start cloud agents and send phone notifications. Permissions are bypassed in a session and the sandbox confines only the shell, so a session (or text it read in a file) could have acted on your Drive. The old loop had the same opening.

**Assumed:** off. forge starts Claude Code with `--strict-mcp-config`, so a session has no MCP server and no connector, and it refuses `RemoteTrigger`, `SendMessage`, `PushNotification` and `DesignSync`. Web search stays. **If not:** set `mcp = true` under `[sandbox]` in `forge.toml`; then sessions see every MCP server your account has.

## 11. How strict should the judge be?

Measured on 2026-11-29 with `forge eval judge` (BUILD_LOG has the table): with the precedents first shipped, the judge blocked 6 of the 27 findings you had said to fix. With precedents rewritten to cover your "fix" rulings as well as your "accept" rulings it blocks 16 of 27, and wrongly blocks 8 of the 29 you accepted (before: 3). That second figure is measured on the same rulings the precedents were written from, so it will be lower on new work.

The two mistakes do not cost the same. A finding wrongly let pass is merged and waits on the list you see at `forge findings list`; a finding wrongly blocked costs one more coder session.

**Assumed:** ship the revised precedents (stricter), and keep the judge's rulings final as the brief asks. **If not:** the precedents are plain text in `.forge/precedents.md` of each project; delete the rules you disagree with. If you would rather see every finding the judge waves through before the merge, say so: that is a small change (a hold state before the merge), and it is in `docs/ROADMAP.md`.

## 12. Sessions no longer have subagents, web search or skills

To cut the fixed prompt of every session by about two thirds (DECISIONS D62), a coder now gets `Bash, Read, Edit, Write, Glob, Grep`, a reviewer `Bash, Read, Glob, Grep`, and the judge and classifier no tools. Subagents (`Task`), `WebSearch` and the `Skill` tool are gone, except that a tier with `simplify = true` keeps `Skill` for `/simplify`.

**Assumed:** that is the right trade; the brief and the context pack replace exploration by subagents, and the sandbox already stops most web access. **If not:** add a tool to a role under `[tools]` in `forge.toml` (for example `coder = ["Bash", "Read", "Edit", "Write", "Glob", "Grep", "WebSearch"]`), or set `lean = false` under `[engines.claude]` for everything.

## 13. A blocking finding now needs a failing test

A reviewer's P0 goes back to the coder only when forge has run a test for it and the test fails (DECISIONS D65). A P0 with no test, or with a test that passes, is listed for you at the merge and does not block.

**Assumed:** `[review] require_repro = "require"`, with `uv run pytest -q -p no:cacheprovider {file}` as the command for one test file. **The cost:** a real problem that the reviewer could not, or did not, turn into a test is merged and listed; the reviewer can mark one `UNTESTABLE:` to have the judge rule on it. A project that is not tested with pytest must set `repro_command`. **If not:** `require_repro = "warn"` runs and records the tests and blocks as before; `"off"` ignores them.

## 14. Work moves between your subscriptions on its own

You said the aim is to get the most work done before any limit is hit. With `[schedule] balance = true` (the default), a coder, reviewer or judge job goes to the provider with the most room left for the time its usage windows still run, when that is at least a quarter more than the provider the routing table names. The routing table still says what kind of model a tier needs; Codex and Gemini stand in with their default model at the same effort. The local model, the planner, the classifier and any route you set with `forge route set` are never moved. A provider at its limit no longer makes a job wait while another has room.

**Assumed:** that a Sonnet-tier job may be coded by Codex or Gemini, and the other way round, is acceptable. The run log says each time it happens (`balance`); you are not notified. **If not:** `balance = false` goes back to the routing table and its fallbacks; `cross_check = false` lets a provider review its own code; `providers = ["claude", "codex"]` leaves one out; `forge route set coder sonnet` pins a role.

## 15. Standard and hard beads get their tests written first

A tester session writes the tests for each acceptance criterion before any code, on another provider than the coder's when one has room; the coder may not change them (DECISIONS D70).

**Assumed:** `[tests] tester = ["standard", "hard"]`. **The cost:** one more session per bead (about $0.10 on Sonnet), and a bead whose spec is too vague to test is parked with a question before any code is written. **If not:** `tester = []` turns it off; `tester = ["hard"]` keeps it for hard beads only.

## 16. A tier is promoted from the second failed round

The brief says a failed review round moves a bead up a tier. In the first real run that sent two one-finding fixes, each with the failing test in hand, to Opus at high effort. Now a standard or hard bead moves up after its second failed round; a trivial bead (the local model) still moves up after the first.

**Assumed:** `[review] promote_after = 2`. **If not:** `promote_after = 1` is the brief's rule.

## 17. A private GitHub repository is created for every new project

You asked that everything forge works on goes to GitHub on its own. `forge init` now creates a private repository named after the project on the account `gh` is logged in to, and forge pushes the main branch after every merge.

**Assumed:** private, on your own account, named like the project folder. **If not:** `forge init --no-github` or `--public`; `[ship] github = "off"` and `[ship] push = false` in `forge.toml`. Existing projects are not touched: run `forge github` in one to give it a repository.

## 18. An agent must offer answers when it asks

`forge park` from a coder or a tester is refused without two to four `--option` answers, unless it passes `--open`. You answer by clicking one, or in your own words. The agent's own pick is shown with its reason, as you chose.

**Assumed:** refusing is right, because an agent follows a command's error message more reliably than a line in its prompt. **The cost:** an agent may offer answers that do not cover what you want; "Something else" is always there. **If not:** there is no setting yet; say so and the refusal becomes a warning.

## 19. Follow-ups wait for your click

As you chose: a follow-up shows "Fix it" with an estimated cost and "Not worth it". Nothing is fixed without you.

**If not:** say so, and a setting can queue them all, or only the ones a failing test proves.

## 20. The planning helper assigns when you say yes in the chat

The helper may run `forge assign`, `forge plan`, `forge tier` and `forge followup` for you. It may not answer a question, accept work or stop forge.

**Assumed:** saying "yes, assign it" in the chat is enough. **If not:** say so, and the helper only drafts while a button on the page assigns.

## 21. A project made from the page merges on its own

"New project" on the page sets the ship mode to `local` (forge merges and pushes the main branch itself) and creates a private repository unless you pick otherwise.

**If not:** change `[ship] mode = "pr"` in that project's `forge.toml` to get a pull request per bead that waits for you.

## 22. Haiku gets the first try at a standard bead

After the measurement (D84), a standard bead whose tests were written first is coded by Haiku first, and by Sonnet only when that try fails its checks or its first review.

**Assumed:** a quarter less cost per bead is worth coding sessions that take about four times as long (about 70 seconds against 17 per bead here). **The cost:** thin evidence (six beads, none failed). **If not:** `ladder = ""` under `[routing]` in `forge.toml` turns it off; `ladder = "haiku-med"` tries a lower effort, which may be faster.

## 23. The lead decides for you unless you turn it off

A new project has the lead on (D90 to D92): it answers agents' questions and decides follow-ups from what is written in the project, and passes on only what is yours.

**Assumed:** you want the work done while you are away more often than you want to make every call, and a wrong answer from the lead is cheap to catch because the tests and the review still run on the result. **The cost:** one Opus session per stop (assumed $0.20; not yet measured), and a decision you would have made differently may be built before you see it. **If not:** `forge lead off` for now, or `enabled = false` under `[lead]` in `forge.toml` for good. `max_per_bead`, `follow_ups` and `may_raise_budget` narrow what it does; `[routing] lead` chooses its model.

## 24. forge puts notifications on your Mac's screen

`forge run` shows a macOS notification, with a sound, when a bead waits for you and when it has nothing left to do (D94).

**Assumed:** you run forge in a terminal you are not looking at. **If not:** `desktop = false` under `[notices]`.
