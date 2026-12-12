---
name: forge-spec
description: Turn a rough idea into a written spec and a list of small, checked tasks that forge's agents can build without asking. Use it when the person describes a new feature, page, command or product ("I want a thing that does X", "let's add Y", "spec this out", "plan the next stage") in a forge project. For one small task use forge-refine. It never implements.
---

# From an idea to a spec and tasks

The goal: one page the person agrees with, and tasks a tester can write tests from without asking anybody. Runs go wrong where a spec is silent. You do not implement, and you never start `forge run`: the person does.

## 1. Size it

- One small change: use forge-refine. No spec file.
- A feature (about 2 to 8 tasks): the steps below.
- Bigger: cut it into stages with the person and specify only the first.

## 2. Read before you ask

Read the code the idea touches, `docs/spec/` and the files in `[lead] read_first` of `forge.toml`. forge's agents have no web access: if the idea depends on outside facts (a device, an API, a file format), look them up now and write a digest to `docs/reference/<name>.md` with the source of each fact.

## 3. Ask at most 5 questions

Ask only where the answers give a different product: what the user sees, what happens in a case the idea leaves open, what is left out. Ask one at a time, each with 2 to 4 complete answers and your recommended one first. For everything else take the obvious default and write it down in step 4. Never ask what the code or the documents already answer.

## 4. Write `docs/spec/<name>.md`, one page

- **What and why**: three lines.
- **What it does**: numbered behaviours, each with a real example and real numbers ("after 10 steps of 0.7 m the page shows 7 m").
- **Not included**.
- **Supported**: sizes, ranges and inputs that must work.
- **Decisions**: the person's answers from step 3.
- **Defaults taken**: each default you chose, one line each.
- **For you to look at**: what only a person can judge (how a page reads, anything on real hardware).

Say behaviour, not implementation. If it grows past one page, the stage is too big.

## 5. Confirm the short list

Show the person only the Decisions, the Defaults taken and Not included, and ask what is wrong. People wave long text through; this list is where a wrong assumption is caught.

## 6. Write the tasks to `.forge/plan/<name>.json`

```json
{"name": "<name>", "spec": "docs/spec/<name>.md", "tasks": [{"key": "steps", "title": "core: count steps",
  "description": "What to build and why, the files and interfaces. Supported: ...",
  "acceptance": ["step_count() is 10 after 10 peaks", "LOOK: the page reads well"],
  "tier": "standard", "work_type": "feature", "writes": ["src/steps.py"], "depends_on": []}]}
```

- Make each task independently testable. Use `depends_on` for prerequisites.
- Choose `fix`, `feature` or `refactor` for `work_type` when clear. In `writes`, list expected edits as literal relative paths. Forge orders tasks that share a file or folder. Check the parallel groups in the dry run.
- Each criterion is one statement a test can decide, with the spec's own numbers. What only a person can judge starts with `LOOK:` (no test is written for it; it is listed for the person after the merge). Prefer a measurable wording: "no two text boxes overlap" can be tested from the layout code.
- The description says what is supported and what is out of scope.
- `tier`: `trivial`, `standard`, or `hard` (several modules, timing, hardware).

## 7. Create and check

1. Commit the spec, any digest and the plan file: the agents work in their own checkouts and see only what is committed.
2. `forge plan apply <file> --dry-run`, fix what it lists, then `forge plan apply <file>`.
3. `forge lead check` reads the tasks against the spec. Fix each problem in the bead (`bd update`) and in the file.
4. Show the person the list of tasks. On their word: `forge assign <id>` for each. Then tell them `forge run --dry-run` shows the cost forecast.
