# Project memory

Forge stores review lessons in each project's `.forge/lessons.md`. It can now retrieve an older lesson when today's task mentions the same file or topic. The coder and tester use the task and the files suggested by Forge's context search. The reviewer uses the task and the changed files.

```sh
forge lessons search "src/forge/speccheck.py"
forge lessons search "mixed criteria" --json
forge lessons show
forge lessons add "Check that a review range includes testable criteria in the middle."
forge lessons remove 3
```

Use the number from `show` or `search` when removing a lesson. Search shows why each rule matched, its current number and how many distinct tasks supplied confirmation. The JSON includes matching rules and their recorded paths.

## How it works

1. A confirmed blocking finding becomes a short lesson. If a ruling is missing or invalid, Forge still blocks conservatively and leaves it out of memory. A separate question for a person or reaching the review-round limit no longer drops confirmed lessons.
2. Repeated confirmations of the same normalized rule share one Markdown entry. Project-local metadata in `.forge/state/lesson-sources.jsonl` associates a rule fingerprint with a task ID and a relative file path. It contains no copied review prose. Older rules without metadata still match by text.
3. An exact file match comes first, followed by the number of shared terms, distinct confirming tasks, and recency. Unused slots retain recent rules. The selected rules appear in their original order. The default limit is 20 rules. Set `max_in_prompt = 0` under `[lessons]` to omit them from briefs.
4. Markdown is the source of truth. Removing a rule stops it appearing in search and briefs. Editing its wording can break the link to earlier file metadata. Removing text does not purge the append-only metadata. Reintroducing identical wording can reconnect it to its history.

This is local text and path matching. No embedding service or extra model call is required. Search favors exact words of four or more characters. It can miss synonyms and unrelated files with similar names can match. A lesson is a reminder to verify a change. It cannot authorize a merge or override a test.

The [Phase 3 trial](evidence/phase3.md) supplied a real failure for a [controlled memory replay](evidence/phase4.md).
