# bd lets only the holder reassign an in-progress bead

**What happened.** Every handover in the state machine (coder to reviewer, judge to coder, and so on) reassigns a bead whose status is `in_progress`. bd 1.3.4 refuses that unless the caller *is* the current assignee: `cannot reassign <id>: held by "Ralph" (in_progress)`. forge's dispatcher ran `bd` as the actor `forge`, so on the real `bd` no bead would ever have moved. The tests did not see it, because the fake `bd` allowed the update and the contract test only reassigned an `open` bead.

**What is true about bd.**
- `--force` overrides the refusal, but `--force` and `--if-assignee` cannot be used together, so forcing would throw away the race guard.
- Run as the holder (`BEADS_ACTOR=<current assignee>`), the update is allowed and `--if-assignee` still works. A non-holder can still add notes and labels and change the status.

**What forge does.** Every transition carries `if_assignee=<the assignee forge read>`, and `BdTracker.update` runs a guarded reassignment as that holder. One call still changes labels, assignee, status and notes, and a bead that changed in between is refused with exit 13 instead of overwritten.

**The lesson for tests.** A fake must refuse what the real tool refuses, not only accept what it accepts. The fake `bd` now enforces the holder rule, and the contract test (memory, fake and real `bd`) hands an in-progress bead over and back.
