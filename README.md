# Forge

Forge is a software development workspace for your desktop, browser and terminal. You write down what you want as small tasks, and forge has AI agents write the tests, write the code, review it and merge it. Independent tasks can run in parallel. A lead agent answers the team's questions from your plan, so the work keeps moving while you do something else.

See the [changelog and Git versioning guide](CHANGELOG.md) for release history and instructions for checking out a specific build. Run `forge --version` to identify your installed version.

## Get started

**[Download Forge for Apple silicon Macs](https://github.com/RBastian32/forge/releases/latest/download/Forge-macOS-arm64.zip)** · [Release notes and checksums](https://github.com/RBastian32/forge/releases/latest) · [Windows preview via WSL2](docs/STUDIO.md#windows-preview)

### Open the Mac app

1. On an Apple silicon Mac running macOS 14 or later, unzip the download and move **Forge.app** to Applications.
2. Open **Forge** and choose **Connect tools**. Git, uv and Beads are needed for project work. Sign in to Claude for planning. Other tools depend on the project.
3. Describe an idea, choose **Review plan**, then **Create project**. New projects default to local storage.

This early build is signed ad hoc and has not been notarized by Apple. If macOS blocks it, use the source install below. The app includes Python and the visual testing libraries. Install Chrome separately for visual checks. The app and the terminal command are separate installs.

### Install the `forge` command

With Git and [uv](https://docs.astral.sh/uv/) installed, run the following in Terminal.

```sh
git clone https://github.com/RBastian32/forge.git
cd forge
uv tool install --python 3.13 --editable '.[visual]'
forge app
```

Already downloaded the source ZIP? Unzip it, open Terminal in the folder containing `pyproject.toml`, and run just the last two commands. Keep the folder in place because the install uses its files directly.

If the shell cannot find `forge`, run `uv tool update-shell`, reopen Terminal and try `forge app` again. Leave the terminal running while you work. The default local address is [http://127.0.0.1:8765](http://127.0.0.1:8765). Press Control-C to stop the server.

### Update an existing install

For a Git checkout, stop Forge and run these commands in the checkout.

```sh
git switch main
git pull --ff-only
uv tool install --reinstall --python 3.13 --editable '.[visual]'
forge app
```

For the Mac app, quit Forge and replace it with the latest download. This release has no online update feed. For a source ZIP, download a fresh copy and run the last two commands in its extracted folder.

See the [Studio and desktop guide](docs/STUDIO.md) or explore [five generated apps and their measured results](docs/evidence/product/README.md).

## How it works

A task is called a **bead**. It has a description and numbered acceptance criteria. A bead goes through these steps:

1. **Tests first.** For a standard or hard bead, a tester agent writes tests from the bead's criteria and checks that they fail. A trivial bead goes straight to the coder.
2. **Code.** A coder agent makes the tests pass, on its own branch.
3. **The gate.** Your project's own check (tests, lint, a build) must pass before the work is handed on.
4. **Review.** A reviewer, on a different model when one is available, reads the change. A finding only blocks when the reviewer proves it with a test that fails.
5. **Merge.** forge merges the work and pushes it.

One process, `forge run`, does all the bookkeeping: which bead is next, which model does it, waiting when a usage limit is reached, retries, branches, merges and cost records.

When something stops (an agent has a question, a review cannot be settled, a session keeps failing), the **lead** reads the question, the bead and your plan, and decides. It passes a question on to you only when it is yours: what the product should do, anything on real hardware, spending past a limit. You can read everything it decided, and you can turn it off.

## What you need

| Tool | Needed | For |
|---|---|---|
| macOS | recommended | built and tested on Mac, with an experimental [Windows launcher via WSL2](docs/STUDIO.md#windows-preview) |
| `git` | yes | branches and merges |
| [`uv`](https://docs.astral.sh/uv/) | yes | installs the CLI and manages Python 3.13 |
| [`bd`](https://github.com/gastownhall/beads) (beads) | yes | stores the beads |
| `claude` (Claude Code), signed in | yes | the agents |
| `codex`, `agy` (Gemini), signed in | depends on routes | a second and third provider, so reviews come from another model and usage is spread |
| `gh`, signed in | for GitHub projects | creating a private GitHub repository, pull requests |
| Herdr (`herdr-app`) | optional | a ready-made window layout |

The app and setup checks use cached Gemini usage. A missing or expired reading appears as unknown. To let the router run `agy -p /usage`, set `agy_usage_probe = true` under `[rate_limits]` in `forge.toml`. That command can open a browser sign-in. Actual Gemini coding and review sessions still use `agy` when assigned.

Run `forge doctor` to see which tools are missing and how to set them up.

## Set up a project

Run `forge app` and open **Projects** to [describe your idea](docs/evidence/forge-welcome.png). Check the suggested starter and choose **Review plan** to refine the first version. **Create project** sets up the files, installs dependencies and runs checks. Web starters open in Preview. **Local only** is the browser default.

Review the draft in **Plan with Forge** and send it when ready. Approve the tasks in chat, then choose **Start**. On small screens, open **Plan** to reach chat. The [creation and delivery guide](docs/DELIVERY.md#create-a-project-from-an-idea) covers starter choices, screenshots, restoring versions and sharing a build.

You can also create a project from the terminal.

```sh
forge init ~/projects/my-thing --prefix mt --human yourname --mode local
cd ~/projects/my-thing
```

- `--prefix` is the short name in front of each bead's id (`mt-a1b`).
- `--human` is your name in the tracker.
- `--mode local` means forge merges into `main` itself. `--mode pr` opens pull requests for you to merge.
- By default forge also creates a private GitHub repository. Add `--no-github` to skip that.
- For a project that is not Python, add `--no-uv` and set your own check with `--gate "<command>"`.
- For npm with Vitest, commit both `package.json` and `package-lock.json` and use `--no-uv --gate "npm test"`. For an unknown npm runner, Forge warns and disables tester sessions and proof checks until configured. [See the setup notes](docs/CODER_PILOT.md#reliability-changes).

`forge init` writes `forge.toml`, the project's settings. The settings you are most likely to change:

```toml
[project]
gate = "uv run ruff check && uv run pytest -q"   # must pass before any handoff
facts = "What every agent should know about this project."

[spend]
per_bead_usd = 4.0     # a bead that costs more than this stops and asks
per_day_usd = 20.0     # shared by every forge project on this machine

[lead]
enabled = true                        # the default for `forge lead on|off`
read_first = ["README.md", "docs"]    # where your plan is written down
```

The lead decides from what is written. Put the plan, the reference facts and the reasons in the files named in `read_first`; the better they are, the fewer questions reach you.

## Plan, test and monitor work

[The delivery guide](docs/DELIVERY.md) covers parallel groups, browser interactions, screenshot checks and the desktop dashboard. Run `forge app` to see [worker activity](docs/evidence/forge-overview.png) and compare [results by task type](docs/evidence/forge-results.png).

Choose **Preview** in `forge app` to [try a local web build alongside chat](docs/DELIVERY.md#live-web-preview). Switch between the main project and a worker’s copy, test three screen sizes and see changes after a rebuild. In **Main project**, [select an element and describe a change](docs/DELIVERY.md#edit-a-visual-element). Compare the draft with the original, review the checks and approve or discard the edit. [See the editor](docs/evidence/forge-element-edit.png).

## Give it work

**From an idea.** In Claude Code, describe what you want ("I want a page that shows steps and distance"). The forge-spec skill asks you at most five questions, writes a one-page spec to `docs/spec/`, writes the tasks to a file, and creates and checks them:

```sh
forge plan apply .forge/plan/activity.json --dry-run   # what it would create; a mistake creates nothing
forge plan apply .forge/plan/activity.json             # creates the beads, in order
forge lead check                                       # reads them against your plan
```

When you revise an existing plan, run the dry run again. It lists changed fields and removed tasks. Reconcile changes with the tracker before using `--assign`. Forge leaves removed tasks untouched.

### When the design depends on something untested

[Replay the workflow benchmark](docs/evidence/workflow-method.md) to compare two Forge versions on a simulated course portal and four smaller tasks. [See the measured results](docs/evidence/workflow-dec14.md).

Studio's planning chat and the spec skill look for assumptions that could change the design. For instance, a test with a fictional course page can show that the reader handles that page. A separate check can establish whether the student can actually reach a document through their course site.

1. **Discovery.** Compare available approaches with the evidence and access you have. For a second opinion on a draft, use `forge plan discover <file>`. This asks the configured lead for one review with a $3 session budget. It creates no tasks. The regular dry run uses no model.

   To look before there is a draft, use `forge investigate "<what you want>" --sample <dir>`. It lists the decisions, the beliefs that could be wrong and the alternatives, runs read-only checks on a copy of the sample, and saves a report: what was observed, what changed, the options, the unknowns, a recommendation and the next check. A routine edit is passed straight on. `forge investigate demo` runs two fictional samples, `forge investigate show` prints the last report. No model is used unless you add `--ask`. It creates and assigns nothing.

   For a goal in a subject the project has never dealt with, give it what you have: `forge investigate "<the goal>" --docs <dir> --sample <dir>`. `--docs` is a folder of saved documents, each starting with `Source: <address>` and `Retrieved: <date>` when you know them. `--sample` is a disposable export as CSV. Forge searches every document, takes a first look at the tables and drafts the checks itself: it holds a rate a document states against the rows, and it compares the options in a column only where nothing else that was recorded differs. The report keeps what a document says apart from what was observed, lists every document it searched and what it did not search, and says which parts of the goal nothing speaks to. Forge fetches nothing unless you ask: `--research preview` shows the search queries it would send to two public services (Wikipedia and GitHub, no account), and `--research public --topic "<public subject>"` sends them, within limits on queries, pages and time, at no cost. The pages are kept so that `--replay <dir>` reads them again offline, and a replay is labelled as a recording. For a question the table checks cannot answer (how the shape of a curve goes with an outcome, or which option is better when whole sessions share one option), forge generates a small experiment in a closed language, has a separate validator read it, runs it in a sandbox with no network (macOS only today; elsewhere it is shown and not run), and judges it by a rule fixed beforehand. Add `--iterate` to have forge go on when that first pass leaves a comparison open: it designs a follow-up check from what it observed (for example the same comparison on only the rows where the options were recorded alike), validates and runs it the same way, and reports what changed, why it stopped and what you would need to record. See [docs/DISCOVERY_GOALS.md](docs/DISCOVERY_GOALS.md).
2. **Prototype.** Add a small task with a `prototype` string describing what a person should try after merge. Include automated acceptance criteria as usual.
3. **Planning.** Keep independent work in the plan. If the design is uncertain, add the dependent tasks after reviewing the observation. Reuse the same plan name and task keys.
4. **Execution.** Use `depends_on` for consumers. After approval, `forge plan apply <file> --assign` assigns work. The existing dispatcher runs ready tasks in parallel and gives dependent agents the observations that informed their task.
5. **Validation.** Put a `validation` check on the task that delivers the user outcome. The check happens on the merge target, including the epic branch for a planned child. It can hold subsequent work and epic integration. It does not delay the merge of the checked task itself.

For example, save this as `.forge/plan/import.json` in a project.

```json
{
  "name": "import",
  "tasks": [
    {
      "key": "reader", "title": "Prototype a single document import", "tier": "standard",
      "description": "Read one visible item through normal controls. Supported: one course and one PDF.",
      "acceptance": ["The test course yields one PDF", "An empty module yields no files"],
      "prototype": "Open one real course and confirm a PDF imports from a nested module."
    },
    {
      "key": "calendar", "title": "Build a week view", "tier": "standard",
      "description": "Show local events. Supported: up to 100 events per week.",
      "acceptance": ["Seven days are visible", "An empty week shows zero events"]
    },
    {
      "key": "sync", "title": "Sync the document list", "tier": "standard",
      "description": "Update the local list. Supported: up to 100 PDFs.",
      "acceptance": ["A duplicate is stored once", "A changed PDF replaces its old version"],
      "depends_on": ["reader"],
      "validation": "Run the sync twice and confirm the real document appears exactly once."
    }
  ]
}
```

Use **Review result** in Studio or find the task ID in `forge inbox`. Enter a short, non-sensitive observation. It goes into the tracker and can appear in prompts and history. Never include credentials, private links, account data or document contents.

```sh
forge verify demo-1 --failed "No download control appeared"  # keep dependent work waiting
forge decide demo-1 "Support nested modules" --fix       # optional, request a revision
# Retest after the correction merges.
forge verify demo-1 "One document imported from a nested module"
```

Use at most one check per task. Both fields are optional. Ordinary `LOOK:` items remain review reminders. Studio can submit a named plan through `forge plan apply -` on standard input. Only a person can record a result.

**By hand**, one bead at a time:

1. Write a bead.

   ```sh
   bd create "Add a greet command" \
     -d "The program has no way to greet. Add \`greet <name>\`, which prints a greeting." \
     --acceptance "1. \`greet Ada\` prints \`Hello, Ada!\`
   2. With no name it prints \`Hello, world!\`
   3. Supported: names of 1 to 100 characters; anything longer is out of scope."
   ```

   Number the criteria and say what is supported. A tester writes tests from exactly this text.

   Some things only you can judge: how a page reads, anything on real hardware. Start such a criterion with `LOOK:` (`4. LOOK: the greeting reads friendly`). No test is written for it, a review cannot block on it, and `forge inbox` lists it for you after the merge. In the app, click **I checked the result** when you finish that check. `forge spec` warns when a criterion reads like a judgment by eye and is not marked.

2. Give it a difficulty, check it, and assign it. The id is printed by `bd create`.

   ```sh
   forge tier mt-a1b standard     # trivial, standard or hard: decides which model works on it
   forge spec mt-a1b              # says what is missing, if anything
   forge assign mt-a1b            # hands it to the coder
   ```

3. For a large piece of work, create an epic (`bd create -t epic ...`) and let forge split it: `forge plan <epic>`, then `forge plan show <epic>` and `forge plan approve <epic>`.

4. Before a long run, let the lead read every waiting bead against your plan in one session. It lists contradictions and unclear criteria, which are the most common reason an agent stops.

   ```sh
   forge lead check
   ```

In Claude Code, `forge skill install` adds five skills: forge-init (set a project up), forge-spec (from an idea to a spec and checked tasks), forge-refine (write and refine one bead with you in conversation), forge-status (what is running and what waits for you) and forge-layout (set up or restore the Herdr windows).

## Run it

```sh
forge run --dry-run     # what would start, on which model, and a cost forecast
forge run               # starts working; leave it running
```

To see what it is doing, in other terminals, or all at once with `forge layout` if you use Herdr:

| Command | Shows |
|---|---|
| `forge board --watch` | the project's status in plain words: how far the run is, what needs you, who is working on what, what waits its turn, what was finished, what the lead decided, and how full your subscriptions are |
| `forge agent coder-1 --watch` | one seat of the team (`coder-1`, `coder-2`, `review`, `tester`, `lead`, `judge`): which task it is on and what it has done, step by step, as sentences |
| `forge decisions --watch` | what the lead decided, newest first: what was asked, what it chose and why (`--follow` prints them as a plain stream) |
| `forge watch`, `forge queue --watch` | the raw view: every tool call, and the queue by state |

`forge layout` builds one Herdr space for the project with three tabs:

- **status**: the board on the left; on the right the lead's decisions, with the lead's own seat and the judge's under them (both are idle most of the time). The judge's pane lists its rulings in the run.
- **agents**: one pane per working seat: the coders side by side, the reviewers and the tester under them. The tester writes a task's tests at a coder's desk before the coder starts; its pane follows it there and lists the tests written in this run, and the coder's pane says when it is waiting for them.
- **run**: `forge run` itself. If `forge run` is already going somewhere else, this tab is left out.

`forge layout --dry-run` prints the steps without running them. After forge is updated the open panes still run the old code: `forge layout --rebuild` closes the status and agents tabs and makes them again (it never touches `forge run` or a tab that holds a pane of yours). `forge layout --restart` restarts a pane whose program has ended.

forge tells you when it needs you and when it is finished: a macOS notification, and Telegram if you set it up (`forge telegram check` tests the connection). Set `[notices] desktop = false` to turn the macOS notification off.

To stop: `forge pause` starts nothing new, `forge stop` ends the run after the sessions that are running, `forge stop --force` ends it now. Nothing is lost; `forge run` picks up where it stopped.

### Run more workers

Forge defaults to two coder slots and one review slot. To try three coders and two reviewers in one project, edit the existing section in its `forge.toml`.

```toml
[slots]
coder = 3
reviewer = 2
```

Each setting accepts 1–16. Run `forge update` with the dispatcher stopped to create the extra checkouts. Use `forge run --dry-run` to see which tasks can start together. After starting a run, `forge agent review-2 --watch` follows the second reviewer.

Reviews and judge decisions share these review slots. They work on separate tasks in separate checkouts. Local merges still run one at a time. More workers share your existing provider quotas and can use them faster.

### Give each task a Ralph and an Alice

With the dispatcher stopped, add these lines under the same `[slots]` heading to let Forge start extra workers as tasks become ready.

```toml
dynamic = true
max_coders = 8
max_reviewers = 4
```

The limits count all workers of each kind, including the checkouts prepared by `forge update`. Set each limit between the corresponding initial count and 16. Dynamic mode is off by default. The Activity view shows current usage and capacity. Use `forge run --dry-run` to inspect the queue before starting.

Each task keeps its own pair of roles. Ralph gets his previous handoff on a retry. Alice gets her previous review and checks the actual change independently. Both see the task, project instructions and relevant evidence. Forge rebuilds their briefs from saved records, so a free worker can continue a task after a restart. Sessions end between stages. The checkouts stay on disk for reuse.

Independent tasks can run together. Dependencies, shared branches and overlapping declared write paths can keep tasks queued. Declare the files or folders each task will change. Forge cannot predict every conflict in undeclared files. When a task depends on earlier work merged into its base, Alice also checks how the pieces fit together. Local merges and their checks remain serialized.

## The lead: let it decide, or decide yourself

```sh
forge lead          # is it on, and how much has it decided
forge lead off      # every question and follow-up waits for you
forge lead on       # the lead answers them
```

The switch works on a running `forge run`; nothing needs a restart. Leave it on when you want the work done while you are away. Turn it off when you are at your desk and want to make the calls.

What the lead does when it is on:

- answers an agent's question from the bead, your plan and the code;
- decides whether a follow-up found during a review is worth fixing now or can be closed;
- restarts a bead that stopped for a passing reason, and allows a bead more money once;
- passes on to you what is not its call: a choice about the product, anything that acts on real hardware or the outside world, a possible secret in the code, dropping work you planned, an epic and its plan, or a bead that keeps stopping.

Some of that is enforced by forge itself, whatever the model says: it cannot drop a bead, raise a bead's budget twice, decide on a possible secret or an epic, or decide more than four times on one bead. The rest (what counts as a product choice) is the lead's judgment, so read `forge decisions` after a long run. When the lead decides something that changes what you see and no test checks it (a layout, a wording), it marks the decision "Look at this"; the closing notice counts these.

The switch keeps honest agents out, not hostile ones: an agent's session is refused `forge lead on|off` and `forge decide`, but the check rests on the session's environment, as it does for every command that is yours.

Everything is on record:

```sh
forge decisions               # what it decided and why, and what it passed on
forge decisions --bead mt-a1b
```

To overrule a decision: `forge decide <bead> "<what to do instead>" --fix`. If the bead is still being worked on, stop it first with `forge park "<why>" --bead <bead>`. A bead you stop yourself is left for you to answer.

## When forge needs you

```sh
forge inbox                             # everything that waits for you, most urgent first
forge decide mt-a1b "Use UTC." --fix    # answer and send it back to the coder
forge decide mt-a1b "Fine." --accept    # merge the work as it is
forge decide mt-a1b "Look again." --review
```

## Look at the results

| You want to | Command |
|---|---|
| See one bead's whole history | `forge show <bead>` |
| See what a review found but did not block on | `forge findings list <bead>` |
| Turn such a finding into a new bead | `forge followup <bead> <finding>` |
| Mark merged work as looked over | `forge done <bead>` |
| See costs | `forge spend`, `forge stats` |

## Project memory

Run `forge lessons search "file or topic"` to see what earlier reviews found. [Project memory](docs/PROJECT_MEMORY.md) prioritizes relevant lessons for coders, testers and reviewers.

## Models and usage

The [Claude-first project settings](docs/claude-first.toml) pair Claude implementation with Codex review. See the [three-way comparison and replay instructions](docs/evidence/routes-dec14.md) for results on five small tasks. The Results & lessons drawer shows coder tokens per acceptance by model and work type.

[Adaptive coder routing](docs/ADAPTIVE_ROUTING.md) compares review results, time and estimated cost per accepted task. Add candidates to a tier and run `forge route show` to preview recommendations. Automatic switching is opt-in. The [20-task benchmark](docs/evidence/phase3.md) compares reliability and speed.

The shorter coder prompt is opt-in with `minimal_coder = true` under `[routing]`. [Pilot results and FreeHand replay](docs/CODER_PILOT.md) explain what was measured. The [experimental FreeHand coder](docs/FREEHAND.md) is available on macOS.

```sh
forge route                    # which model does which job
forge route menu               # the choices
forge route set coder opus     # switch without editing forge.toml
```

forge spreads work over your providers by how full their usage windows are, and waits when one is at its limit. If Claude cannot be reached at all (a network or server outage), forge waits and tries again (5 minutes, then longer), and this does not count as a failed attempt. For Codex and Gemini an outage still counts as a failed session.

## Other things it can do

- `forge service install`: start `forge run` at login and after a crash.
- `forge migrate`: turn a loop-engineering project into a forge project.
- `forge app`: open the local dashboard, manage tasks and inspect routing results and lessons.
- Every command takes `--json`.

## If something goes wrong

| What you see | What to do |
|---|---|
| A tool or a sign-in is missing | `forge doctor` |
| Nothing starts | `forge queue` says why: a limit, a pause, the day's budget, or beads that are not assigned |
| A bead stopped | `forge inbox`, then `forge show <bead>` for the history |
| "forge is newer than this project's setup" | `forge update` |
| The gate fails on `main` itself | forge files a bead for it at once; `forge inbox` shows it first |

## Documents

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the parts, the bead states, the checks along the way.
- [docs/DECISIONS.md](docs/DECISIONS.md): why it is built this way.
- [docs/QUESTIONS.md](docs/QUESTIONS.md): defaults that were chosen for you and are yours to change.
- [docs/BUILD_LOG.md](docs/BUILD_LOG.md): what was built and what was verified.
- [docs/ROADMAP.md](docs/ROADMAP.md): ideas that are not decided.
- [docs/PARITY.md](docs/PARITY.md): every loop-engineering feature and where it is in forge.

## Working on forge itself

```sh
cd ~/forge
uv sync
scripts/check.sh          # ruff, mypy (strict) and the tests
scripts/check.sh --fast   # the same, without the tests that run the real bd
```

No test calls a real model or a real command-line agent; they run against stand-ins.
