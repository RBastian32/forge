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

## Create a project from an idea

Run `forge app` outside a project to open the [project gallery](evidence/forge-welcome.png). Inside a project, choose **Projects**. [See the phone layout](evidence/forge-create-mobile.png).

1. Describe the idea. Try “Build a spending dashboard for my household”. **Add notes** appends a short Markdown or text file. Keep secrets out of the brief.
2. Forge suggests a name, folder and starter locally using keywords. Change any of them. **Review plan** offers a starter-specific question, a suggested first version and space for style preferences. Edit the scope before creating the project.
3. Choose **Local only** or explicitly select GitHub visibility. A new starter saves the idea and notes in `docs/brief.md`, which is included when pushing to GitHub. Use an empty folder. Setting only a project name and folder without an idea or starter retains the original Python setup.
4. **Create project** initializes Git and task tracking and runs checks. Web starters open an example immediately. The example shows the starting layout. The planning assistant and team implement your specific requirements after approval.
5. Review the prefilled message in **Plan with Forge** and choose **Send** to start the Claude conversation. Answer open questions and approve the proposed tasks in chat. Choose **Start** when work is assigned. Inspect the output in **Preview**, open **Code** to read tracked source, or follow progress in **Tasks** and **Team**.

| Starter | What you get |
|---|---|
| Website | Static HTML, CSS and JavaScript under `site/` with Python 3 unittest checks |
| Web app | React, TypeScript, Vite and Vitest |
| Dashboard | React, Tailwind and a Recharts chart with sample data |
| Full-stack app | React plus a FastAPI server and SQLite counter. Preview uses demo data. Run `npm run build` and `uv run api.py`, then open `http://127.0.0.1:8000` to use the database |
| Mobile web app | Responsive React starter with a home-screen icon and a web app manifest. Native packaging and offline storage are separate work |
| Python | A runnable `main.py` and a pytest test with uv and Ruff |
| Existing repository | Choose a trusted local Git checkout on main. Forge detects npm, Python or a supported static folder. Already configured Forge projects retain their existing settings |

Vite starters need a compatible Node installation, npm and registry access. Creating one installs dependencies, writes a lockfile and opts that new project into the Vite watcher. Existing projects run their own configured checks during setup. Use **Local only** when importing an unconfigured checkout with an existing origin to disable automatic pushes. Check the current shipping settings before opening a previously configured Forge repository.

## Project health and versions

- **Health → Run checks** runs the configured project command in the primary checkout with a three-minute timeout. If it succeeds and a web build exists, Chrome checks the entry page at desktop and mobile sizes for missing content, browser errors and horizontal overflow. Install Chrome and Forge’s visual extra for these checks. The report includes the command output and marks missing evidence as unchecked. Task review details require a recorded review for the current clean merge.
- On a clean checkout, Health saves screenshots under Forge’s local state. Check a second version to [compare captures in History](evidence/forge-history.png). History lists up to 30 first-parent commits. Changes to the working files invalidate current health results.
- Stop the team and finish pending visual edits before saving or restoring. **Save version** commits the listed tracked files locally. New files stay untracked. Resolve staged changes separately. **Restore** applies a previous version in a new commit. It requires a clean checkout and matching Forge settings and metadata.
- **Duplicate project** creates a local project from the latest commit in a new folder and runs setup and checks. It leaves out unsaved changes, history, linked remotes and internal Forge and tracker state. Projects containing symbolic links are unsupported.

## Publish and share

**Publish → Connect private repository** uses a signed-in GitHub CLI to create a private repository and push committed history. Check your history first. Existing remotes stay in place.

To share a static site, install the Netlify CLI, sign in and enter an existing site ID. Run **Health** to refresh the on-disk build if the configured command includes a build step. Otherwise build it yourself. **Review deployment** lists eligible files in the first matching static preview folder. This selection uses the files on disk, separate from Vite’s temporary preview. Review JSON and other assets for private data. There is a 128 MiB limit and a 4,096 file limit.

Choose a shareable draft URL or production, review the destination and confirm the upload. Both may be public. Forge checks the file contents and destination again before invoking the CLI. Copy the returned link to share it. Deployment covers static assets only. A database or API needs separate hosting.

## Live web preview

Run `forge app` and open **Preview**. Choose **Main project** to see the primary checkout or **Worker 1**, **Worker 2** and so on to inspect an individual coder’s worktree. A worker’s files can change as the worker takes another task. Check the source before sharing feedback in chat.

[Desktop workspace](evidence/forge-preview.png) · [Phone workspace](evidence/forge-preview-mobile.png)

Forge looks for a UTF-8 `index.html` in the first matching folder under the selected checkout, in this order.

1. `dist/`
2. `build/`
3. `out/`
4. `site/`
5. `public/`

Use a folder containing only the files intended for the browser. Keep secrets, private JSON and source files outside it. The preview reads the build on disk. For compiled sites, run the usual build or watch command in the selected checkout, or use the managed Vite option below. If there’s no build, **Plan a web build** opens chat with an editable request when the composer is empty. Nothing is sent until you choose **Send**.

- The page opens when a build appears. Forge checks the entry page and up to 2,047 other requested paths roughly every two seconds. Changes reload the entry page and reset in-page state. **Reload preview** forces a refresh.
- **Desktop**, **Tablet** and **Mobile** set the viewport to 1440 × 900, 768 × 1024 and 390 × 844. The workspace scales it to fit. Changing sizes keeps the current page and its state. Use **Expand preview** for more room and **Escape** to return.
- Switching views unloads the page and stops polling. Unsent chat text stays in the workspace. The preview address expires after a minute without polling, except while a draft keeps both versions open. Closing Forge stops the listener.
- Use a browser that resolves `*.localhost` to loopback. Tested in Chrome. Each build is served on a separate local origin in a sandboxed frame. Scripts can run and fetch local assets. External API calls, hosted fonts, persisted browser storage, sign-in and form submissions may be blocked. Use trusted builds. This preview does not emulate device hardware or replace testing the deployed application.
- The server reads supported web assets up to 32 MiB each. Hidden paths, links and files outside the build are excluded. Use actual HTML pages or hash routes for navigation.

### Managed Vite preview

For a trusted Vite project, choose **Main project → Start Vite**. The button appears when Node is on your path and the project root contains both `index.html` and `node_modules/vite/bin/vite.js`. Starting the watcher runs project code, including Vite plugins. Forge uses the existing installation and serves a temporary development build on its local preview server. Edits trigger a rebuild and page reload. Hot module replacement and backend servers are outside this workflow.

The watcher pauses after 90 seconds without preview requests unless a draft is open. Returning to Preview resumes it. **Stop Vite** turns it off until you start it again. Quitting Forge also stops the process.

## Edit a visual element

[Desktop editor](evidence/forge-element-edit.png) · [Phone editor](evidence/forge-element-mobile.png)

1. Open **Preview → Main project**. Worker previews are read-only. For Vite, start the watcher and use the entry page. For a static site, open the page to edit. Check that this is the file you maintain. A later build may overwrite edits to generated HTML.
2. Choose **Select element** and click a heading or button. Press **Escape** to cancel selection.
3. In **Quick edit · local**, try “Change text to Publish” on a plain HTML button. Choose **Preview edit**, then try “Make it larger and blue” to refine the same draft. Quick edits support a small set of label and style changes. Ambiguous markup can require a unique ID or a different selection.
4. For a custom request or a component rendered by JavaScript, choose **Claude · custom**. This requires a signed-in Claude CLI and sends the request, selection and up to six relevant source files (55,000 bytes total) to Claude. The CLI receives a $1 budget per request. Only use this option with code you can share.
5. Compare **Before** and **After** or drag the **Split** slider. Open **View changes** to check the file and exact diff, especially when a component appears more than once. Refine the request or choose **Discard** to drop the draft.
6. When the project checks pass, **Approve** saves one existing file locally. You decide when to commit. If the original or other checked inputs changed, discard the stale draft and select again. **Undo edit** restores the last approved file only while its contents and the Git commit still match.

Forge keeps one draft per project while the app runs. A page refresh recovers the pending review. Quitting the app drops it. Undo retains a local copy of the last file in Forge’s project state.

Use trusted projects. Previewing an edit runs your configured checks in a temporary project copy, and rebuilds Vite projects there. The copy excludes hidden files, Git metadata, symlinked source and common caches. It allows up to 300 MiB of project files plus a separate copy of installed Node dependencies. Checks have two minutes to finish. On macOS with `sandbox-exec`, draft checks and builds run offline with writes limited to temporary files. Checks that require Git history, local environment files or network access may fail. Other systems run these commands with your normal user permissions.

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

Run `forge app`. If you have no projects, [set up your first project](evidence/forge-welcome.png). Otherwise, open the project menu beside the Forge logo to switch projects or create another. The browser defaults to **Local only**. The terminal command still defaults to a private repository.

1. **Plan with Forge** opens alongside your work on desktop. On a narrow screen, choose [Plan](evidence/forge-plan-mobile.png). Type your idea or pick a starter and edit it before sending. Review the proposed tasks and tell Forge which to create and assign. **Start** lets the team work through the queue.
2. [Overview](evidence/forge-overview.png) shows active workers, the queue and the first item that needs input. Choose **View all** to expand the list. You can switch views while writing an answer. Refreshing the browser or changing projects discards unsent drafts.
3. **Tasks** shows the board. Select a task to see its history, matching lessons and the last routing recommendation when available. **Team** shows active work, logs and idle workers. **Usage** shows remaining provider allowances.
4. [Results & lessons](evidence/forge-results.png) compares engines, models, effort and task types. Pending reviews are excluded. Missing prices appear as unpriced. A task approved on two different routes counts once overall and once on each route.

The screenshots use a simulated project. See the [benchmark report](evidence/phase3.md) for measured results.
