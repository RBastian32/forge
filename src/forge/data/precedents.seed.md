## General rules (from the human's rulings in the sandbox project, 2026-11; both the "accept" and the "fix" rulings)

- A finding about an input outside the range the spec names (unusual canvas or panel sizes, extreme frame rates, timing settings nobody uses) is not blocking when the result is only degraded output, unless the spec names that input. A crash or corrupted data is covered by the next rule.
- A value the program accepts on its command line or in its configuration and then crashes on or silently mishandles (an unsupported scale that overflows, a build path or an endpoint URL in a form the code did not expect) is blocking: reject the value or handle it.
- A colour, size or option the configuration accepts but the spec does not call out, and that only looks odd (for example a pure black colour override), is not blocking; at most a follow-up.
- A finding that needs a malformed, partial or synthetic feed from an external service, one that has not been seen in real captures, is not blocking when the result is a wrong or missing display that corrects itself. Real captured data that breaks the code is blocking, and so is a feed gap that leaves wrong data in place (values paired with the wrong timestamps, a counter that goes backwards).
- In code that is hard to debug once it runs unattended or on a device (firmware, a wire protocol, a serial or network transport), a demonstrated hang, lost reply, stale state carried across a session, or build failure with the real toolchain is blocking, even when the trigger is unusual.
- A regression is blocking: something that works on main and breaks with this change, even on an unusual input.
- A race that needs another program to change files at the same moment, or a failure of a step that then also fails loudly, is a known limitation, not blocking.
- A problem in a path the spec marks as out of scope, or that a later bead is already filed for, is a follow-up, not blocking.
- A finding that the change does not do what an acceptance criterion says in normal use is blocking, even when the fix is small.
- A wrong result that a user would see in everyday use (wrong team credited, a lost score, wrong time shown, output clipped at the supported size) is blocking.
- A deleted or weakened test, or code that removes files it did not create, is blocking.
- A new finding the reviewer raises in a later round, not about the earlier fix, is ruled like any other: it blocks only when one of the blocking rules here applies; otherwise list it and move on.
- Hand-written test fixtures are acceptable when recorded ones do not exist yet, as long as the files or tests say they are hand-written.
