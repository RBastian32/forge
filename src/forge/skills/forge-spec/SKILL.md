---
name: forge-spec
description: Turn a rough idea into a written spec and a list of small, checked tasks that forge's agents can build without asking. Use it when the person describes a new feature, page, command or product ("I want a thing that does X", "let's add Y", "spec this out", "plan the next stage") in a forge project. For one small task use forge-refine. It never implements.
---

# From an idea to checked tasks

You do not implement, and you never start `forge run`. Use forge-refine for one small change. For a feature plan 2 to 8 tasks. For larger ideas agree on a first stage.

## 1. Discovery

Read the relevant code, `docs/spec/` and `[lead] read_first` in `forge.toml`. Workers lack web access. Document essential outside facts with sources in `docs/reference/<name>.md`. Compare approaches, costs and evidence. Identify unknowns that could change the design. A test fixture alone cannot establish how a particular live system behaves. Respect project access rules. Never put private data into fixtures, prompts or plans.

## 2. Ask at most 5 questions

Ask one at a time, only about choices that change the product, data handling, approach or scope. Give 2 to 4 complete answers, recommended first. Use documented answers and record obvious defaults.

## 3. Prototype when needed

Propose the smallest experiment that resolves a material unknown. State the observation needed to proceed. Plan independent work alongside it. Defer decisions that require the result. Review the observation together before expanding the plan.

## 4. Planning

Write `docs/spec/<name>.md`, one page. Include what and why, numbered behaviours with concrete examples, Not included, Supported inputs and sizes, Decisions, Defaults taken, unknowns and checks for the person. Confirm decisions, defaults and exclusions with them.

Write `.forge/plan/<name>.json`. Example with a human check after merge

```json
{"name": "import", "spec": "docs/spec/import.md", "tasks": [
  {"key": "reader", "title": "Import one document", "tier": "standard",
   "description": "Read a visible item. Supported: one course and one PDF.",
   "acceptance": ["The test course yields one PDF", "An empty module yields no files"],
   "prototype": "Open one course and verify a PDF imports from a nested module.",
   "work_type": "feature", "writes": ["src/reader.py"], "depends_on": []}
]}
```

Use one testable statement per criterion. Use `LOOK:` for ordinary human reminders. Optionally set `prototype` for an experiment or `validation` for the final user outcome, at most one per task. Keep the same plan name and keys. Link consumers with `depends_on`. Give literal paths in `writes` so overlapping edits run in order. Choose fix, feature or refactor and a trivial, standard or hard tier.

## 5. Execution and validation

1. Offer `forge plan discover <file>` for a second opinion on the draft (one lead session, up to $3). Incorporate findings and commit the spec, references and plan so workers see them.
2. Run `forge plan apply <file> --dry-run`, check parallel groups and correct problems, then `forge plan apply <file>`.
3. Run `forge lead check`. Reconcile findings in both the tracker and plan.
4. Show the tasks. Only with approval use `forge assign <id>`. Mention the cost forecast from `forge run --dry-run`.
5. Check `forge inbox`. The person records observations in Studio or with `forge verify <id> "<observation>"`. A failed check (`--failed`) holds dependent work. Discuss revisions. With approval use `forge decide <id> "<change>" --fix` and retest after merge. Validate the original user goal before reporting success.
