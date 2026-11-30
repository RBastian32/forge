# forge

forge plans, codes, reviews, judges and ships work through beads (`bd`). One process, `forge run`, owns a project: it reads the bead states, starts a headless model session only where judgment is needed (plan, code, review, judge), and does everything else in code: routing by difficulty, rate-limit waits, cost records, handoffs, the merge queue, pull requests. It replaces the loop-engineering harness.

```sh
uv tool install --editable ~/forge     # the forge command
forge init ~/projects/new-thing --prefix nt --human you --mode local
forge doctor                           # tools, bd, accounts, the local model, Telegram
forge run                              # or: forge service install / forge layout
```

Day to day:

| You want to | Command |
|---|---|
| See what waits for you | `forge inbox` |
| See what is running and queued | `forge queue --watch`, `forge watch` |
| Answer a question or a parked bead | `forge decide <bead> "<answer>"` |
| Refine and assign a bead | `forge spec <bead>`, `forge tier <bead> <tier>`, `forge assign <bead>` |
| Plan an epic | `forge plan <epic>`, then `forge plan show` and `forge plan approve` |
| Look over merged work | `forge findings list <bead>`, `forge followup <bead> <finding>`, `forge done <bead>` |
| Switch models | `forge route`, `forge route menu`, `forge route set coder opus` |
| Stop new work, or stop | `forge pause`, `forge resume`, `forge stop` |
| Costs and history | `forge stats`, `forge spend`, `forge show <bead>` |

Every command takes `--json`. In Claude Code, `forge skill install` adds the forge-init, forge-refine and forge-status skills.

Documents:

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the parts, the bead states, the checks along the way, how an app would connect.
- [docs/DECISIONS.md](docs/DECISIONS.md): why it is built this way.
- [docs/PARITY.md](docs/PARITY.md): every loop-engineering feature and where it is in forge.
- [docs/QUESTIONS.md](docs/QUESTIONS.md): defaults that were chosen for you and are yours to change.
- [docs/BUILD_LOG.md](docs/BUILD_LOG.md): what was built, what was verified, and the commands to run first on the Mac (the smoke test and the judge evaluation).
- [docs/ROADMAP.md](docs/ROADMAP.md): ideas that are not decided.

Development: `uv sync`, then `scripts/check.sh` (ruff, mypy strict, pytest; no test calls a model or a real CLI).
