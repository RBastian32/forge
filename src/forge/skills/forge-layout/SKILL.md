---
name: forge-layout
description: Set up, restore or refresh the Herdr windows for a forge project - a status tab (the board, the lead's decisions, the lead and the judge), an agents tab (the coders, the reviewer, the tester) and a tab for forge run. Use it when the person asks to set up, open, restore or fix the forge windows, panes, tabs or layout in Herdr, says the panes are empty, stale or bare shells after a restart or an update of forge, or wants to watch what the agents are doing.
---

# The forge windows in Herdr

One Herdr space per project, named after it, with three tabs:

- **status**: the board (`forge board --watch`) on the left; on the right the lead's decisions (`forge decisions --watch`), the lead's seat and the judge's seat under them.
- **agents**: one pane per working seat (`forge agent <seat> --watch`): the coders side by side on top, the reviewer and the tester below.
- **run**: `forge run` itself. It is the work, not a view.

## Do this

Work in the project's folder (the one with `forge.toml`); every command also takes `--project <dir>`.

1. Look first: `forge layout --dry-run` prints the steps and runs nothing. Read its notes.
2. Then pick one:
   - Nothing there yet, or panes are missing: `forge layout`. It only adds what is missing and can be run again safely.
   - Panes show old output, look broken, or forge was updated since they were opened: `forge layout --rebuild`. It closes the status and agents tabs and makes them again. It never starts, stops or closes `forge run`, and it leaves alone a tab that holds a pane forge did not make.
   - A pane's program has ended (after a restart of the Mac): `forge layout --restart`.
3. Check: run `forge layout --dry-run` again. It should say that the layout is complete. Tell the person the name of the space and what each tab shows.

## What the notes mean

- "forge run is already going for this project (started elsewhere)": no run tab is made, because a second `forge run` would exit at once. The views still show that run. This is fine.
- "the pane exists but no forge run holds this project": the run pane is there and `forge run` is not running. Ask the person before starting it: `forge layout --restart` starts it, and that starts agents working and spending.
- "the tab `forge` is from the earlier layout": follow what the note says about which panes are still used.
- "pane names could not be read": Herdr's saved layout was not found, so existing panes cannot be recognised. Do not run the steps; say so.

## Rules

- Use `forge layout` for all of this. Do not build the panes by hand with `herdr-app do`, and never close a tab or a pane that forge did not make.
- Never start, stop or restart `forge run` unless the person asked for that: it starts or ends paid work. `forge layout` on a project where nothing runs yet opens the run tab and starts it, so say that before you run it.
- If `herdr-app` is not installed, say so; the same views work in any terminal: `forge board --watch`, `forge agent coder-1 --watch`, `forge decisions --watch`.
- To see whether anything waits for the person, use `forge inbox`.
