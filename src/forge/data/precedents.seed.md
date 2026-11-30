## General rules (forge's defaults; your own rulings are added below and count for more)

- A finding that the change does not do what an acceptance criterion says in normal use is blocking, even when the fix is small.
- A wrong result, a crash or lost data on input a person would really give is blocking.
- A regression is blocking: something that works on the base and breaks with this change.
- A deleted or weakened test, or code that removes files it did not create, is blocking.
- A finding about an input outside the range the spec names, or one no real user or file would contain (astronomically large numbers, absurd sizes, hand-built malformed data), is not blocking unless the spec names that input. When the reviewer itself calls the trigger unrealistic, it does not block.
- Output that only looks odd, and an option the spec does not call out, are not blocking; at most a follow-up.
- A real problem outside what the bead asked for, or one a later bead is already filed for, is a follow-up, not blocking.
- A race that needs another program to change files at the same moment, or a failure of a step that then also fails loudly, is a known limitation, not blocking.
- A new finding raised in a later round, not about the earlier fix, is ruled like any other.
- Hand-written test fixtures are acceptable when recorded ones do not exist yet, as long as the files or tests say they are hand-written.
