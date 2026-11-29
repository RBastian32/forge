# Your task: suggest a difficulty tier

Read the bead above and choose the tier that fits. Do not read the repository and do not run commands; the bead's text is enough.

- **trivial**: a small, mechanical change in one place with an obvious right answer: a rename, a text or constant change, a missing flag, a doc fix, one more case in an existing table with a test to copy. A small local model can do it.
- **standard**: ordinary feature or bug work in one area of the code, with clear acceptance criteria.
- **hard**: work that spans several modules or changes an interface between them; shared state, concurrency, timing or firmware; unclear or risky design; anything where a wrong result is costly or hard to notice.

When in doubt between two tiers, choose the higher one. Your final message must be one JSON object and nothing else:

```json
{"tier": "standard", "reason": "one sentence"}
```
