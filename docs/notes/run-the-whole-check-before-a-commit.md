# Run the whole check before a commit

One commit on `build/forge` (`1fb7000`) went out with a lint error (an import order in a test), because only the touched test files were run with pytest before committing, not `scripts/check.sh`. The next full check and the fresh-context reviewer both caught it.

Lesson: `scripts/check.sh` (format, lint, types, tests) before every commit, also for "docs and tests only" commits; `--fast` is enough when no tracker code changed.
