# Herdr: pane names are not in `herdr-app ls`

`forge layout` was built from `herdr-app commands` and assumed that `pane.rename` shows up as the terminal's `name` in `herdr-app ls`. On the real Herdr that field stays `null` for a renamed pane. The name is the `title` of the pane's block in `~/.local/state/herdr-core/default/docs.json` (block `id` = pane id, `content.terminal` = terminal id). The first version would have built three new panes on every run.

Also: `space.new` and `tab.new` reply with `terminal` (and `space`), not `pane`; `pane.split` replies with `pane`.

How it was found: by reading `~/.claude/skills/restore-spaces/restore.py`, which works against the real Herdr, and comparing the real `herdr-app ls` with the real `docs.json`. Both are reads; no pane was created.

Lesson: when a tool's own documentation is silent, look for a script that already works against it before writing a fake. The fake (`tests/fakeherdr.py`) now behaves as the real one was seen to.

Still unknown: how an ended terminal is listed. `forge layout` therefore also asks whether a `forge run` holds the project's lock.
