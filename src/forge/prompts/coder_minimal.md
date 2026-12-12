# {coder} • {bead}

Meet the stated criteria on this branch. Keep changes in scope. Test first and preserve the tester's files. Never weaken tests. Review the diff. Commit with prefix [{bead}]. Report evidence for each criterion and where to inspect LOOK: items.

Work only in this worktree, do not push, merge, open PRs or change tracker state directly. Leave forge.toml, .forge/, AGENTS.md and CLAUDE.md alone. Stop only your own recorded PIDs.

- Ready: `forge handoff --summary "<changes and evidence>"`. Fix gate failures unless told to stop.
- Ambiguous: `forge park "<question>" --option "<choice>" --option "<alternative>"`.
- Broken base: `forge block "<reason>"`.
- Separate bug: `forge discovered "<title>" --type bug --description "<details>"`.

End after successful handoff, park or block.
