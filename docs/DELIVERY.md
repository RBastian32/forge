# From a task list to a checked build

## Plan parallel work

Use `forge plan apply tasks.json --dry-run` to see which tasks can start together. The same scheduling rules apply to children from the epic planner. A minimal plan looks like this.

```json
{
  "name": "reports",
  "tasks": [
    {
      "key": "csv",
      "title": "Fix missing CSV headers",
      "description": "Preserve the header row. Supported: UTF-8 exports.",
      "tier": "standard",
      "work_type": "fix",
      "writes": ["src/export.py"],
      "acceptance": ["An empty export includes the header line."]
    },
    {
      "key": "page",
      "title": "Add the report page",
      "description": "Show the report summary. Supported: desktop and mobile.",
      "tier": "standard",
      "work_type": "feature",
      "writes": ["web/report"],
      "acceptance": ["The page shows the count from the report."]
    },
    {
      "key": "format",
      "title": "Extract the CSV formatter",
      "description": "Move formatting to a shared helper. Supported: UTF-8 exports.",
      "tier": "standard",
      "work_type": "refactor",
      "writes": ["src/export.py", "src/formatter.py"],
      "acceptance": ["Existing CSV fixtures stay byte identical."]
    }
  ]
}
```

The first two tasks can run together. The formatter waits for the CSV fix because both declare `src/export.py`. Dependencies are saved in the tracker. Available worker slots and provider limits determine actual start times. A task can start once its own prerequisites finish without waiting for an entire group.

- Use `depends_on` for logical dependencies. Forge respects these before ordering overlapping edits. It compares literal relative paths, including folders and their descendants, case-insensitively.
- Both new fields are optional. List implementation and test files where practical. The planner cannot infer undeclared writes or resolve symlink aliases. These are scheduling hints for tasks in a single plan. They do not lock files against other plans.
- Specify `fix`, `feature` or `refactor` when known. Otherwise Forge uses the tracker's issue type or an unambiguous leading verb. Unknown work uses the tier history.
- Run the dry run again after editing an applied plan. Reconcile changed assignments, dependencies or file declarations before assigning. The group view shows the whole plan including existing tasks.

If approval of an epic stops after creating some children, retry `forge plan approve <epic>` with the same plan. If the plan has changed or Forge cannot verify the original after an upgrade, use `forge plan reject <epic> "<why>"` to close those partial children and request a fresh plan.

## Browser checks for static websites

Install Chrome and the optional dependencies from the Forge checkout with `uv tool install --editable '.[visual]'`. In your project, build a static site under `dist/` and place `visual.json` beside that directory. Serve only assets intended for the browser in this directory.

```json
{
  "root": "dist",
  "cases": [
    {
      "name": "save",
      "path": "/",
      "steps": [
        {"click": "#save"},
        {"expect": "output", "text": "Saved"}
      ]
    }
  ]
}
```

A step can also fill a form field with `{"fill":"#title","value":"Weekly report"}`. Assertions require visible text and exact wording after whitespace normalization. Each case runs separately at 1440×900 and 390×844. Chrome uses fresh browser contexts with the local build served from a synthetic origin. Ordinary requests to external services fail. This mode is for trusted static builds and does not run a backend or sign in to third-party sites.

1. Run `forge visual`. Missing baselines fail and leave current captures in `visual-results/`.
2. Inspect the images. Run `forge visual --update` as a person to approve the goldens. All browser steps must pass before Forge writes baselines.
3. Commit `visual-baseline/` and ignore `visual-results/`. Add `&& forge visual` after the existing test and build commands in the project's gate. The machine running the gate needs the same Chrome, fonts and optional Forge dependencies. Use `forge visual --json` for per-viewport errors.

A changed pixel, horizontal document overflow, a JavaScript exception or failed step fails the check. Image differences are written beside current captures. Comparisons cover the viewport at the end of each scenario. Dynamic content, clocks, fonts and platform changes can cause differences. Stabilize these inputs before approving a baseline. Keep `LOOK:` criteria for subjective checks.

## Project workspace

Run `forge app`. If you have no projects, [set up your first project](evidence/forge-welcome.png). Otherwise, open the project menu beside the Forge logo to switch projects or create another. A private GitHub repository is selected by default. Choose **Local only** to skip GitHub.

1. **Plan with Forge** opens alongside your work on desktop. On a narrow screen, choose [Plan](evidence/forge-plan-mobile.png). Type your idea or pick a starter and edit it before sending. Review the proposed tasks and tell Forge which to create and assign. **Start** lets the team work through the queue.
2. [Overview](evidence/forge-overview.png) shows active workers, the queue and the first item that needs input. Choose **View all** to expand the list. You can switch views while writing an answer. Refreshing the browser or changing projects discards unsent drafts.
3. **Tasks** shows the board. Select a task to see its history, matching lessons and the last routing recommendation when available. **Team** shows active work, logs and idle workers. **Usage** shows remaining provider allowances.
4. [Results & lessons](evidence/forge-results.png) compares engines, models, effort and task types. Pending reviews are excluded. Missing prices appear as unpriced. A task approved on two different routes counts once overall and once on each route.

The screenshots use a simulated project. See the [benchmark report](evidence/phase3.md) for measured results.
