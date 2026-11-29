## General rules (from 38 decisions in the sandbox project, 2026-11)

- A finding about an input outside the range the spec names (unusual canvas or panel sizes, extreme frame rates, extreme or absurd values, settings nobody uses) is not blocking unless the spec names that input.
- A colour, size or option the configuration accepts but the spec does not call out (for example a pure black colour override) is not blocking; at most a follow-up.
- A finding that needs a malformed, partial or synthetic feed from an external service, one that has not been seen in real captures, is not blocking. Real captured data that breaks the code is blocking.
- A race that needs another program to change files at the same moment, or a failure of a step that then also fails loudly, is a known limitation, not blocking.
- A problem in a path the spec marks as out of scope, or that a later bead is already filed for, is a follow-up, not blocking.
- A finding that the change does not do what an acceptance criterion says in normal use is blocking, even when the fix is small.
- A wrong result that a user would see in everyday use (wrong team credited, a lost score, wrong time shown, output clipped at the supported size) is blocking.
- A deleted or weakened test, or code that removes files it did not create, is blocking.
- When the reviewer raises new findings in a later round that are not about the earlier fix, they do not block; list them and move on.
- Hand-written test fixtures are acceptable when recorded ones do not exist yet, as long as the files or tests say they are hand-written.
