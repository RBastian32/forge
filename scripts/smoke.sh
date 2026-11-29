#!/bin/sh
# A real, small run of forge on a throwaway project, with spend caps.
# It starts real model sessions, so only you run it; the build never did.
#
#   scripts/smoke.sh                 one standard bead on Claude (about $1-3, capped)
#   scripts/smoke.sh --local         also one trivial bead on the local model (free)
#   scripts/smoke.sh --setup-only    make the project and the beads, start no session
#   SMOKE_DIR=/some/dir scripts/smoke.sh    where to put the project
#
# The project is a new folder (default: ~/forge-smoke-<date>-<time>). Nothing
# outside it and its worktree folder beside it is touched; ~/projects/sandbox
# is never used. Delete both folders when you are done.
#
# Caps: at most 4 sessions; coder $1.00 and 30 turns, reviewer $0.60 and 20
# turns, judge $0.40 and 8 turns, 15 minutes per session.
set -eu

FORGE_REPO="$(cd "$(dirname "$0")/.." && pwd)"
forge() { uv run --quiet --project "$FORGE_REPO" forge "$@"; }

LOCAL=""; SETUP_ONLY=""
for arg in "$@"; do
    case "$arg" in
        --local) LOCAL=1 ;;
        --setup-only) SETUP_ONLY=1 ;;
        -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

DIR="${SMOKE_DIR:-$HOME/forge-smoke-$(date +%Y%m%d-%H%M%S)}"
ME="${SMOKE_HUMAN:-$(id -un)}"
echo "== forge smoke test in $DIR =="

forge init "$DIR" --prefix smk --human "$ME" --mode local --slots 1
cat >> "$DIR/forge.toml" <<'TOML'

# --- added by scripts/smoke.sh: tight caps for a smoke run ---
[session]
timeout = "15m"

[budget.coder]
max_turns = 30
max_usd = 1.0

[budget.reviewer]
max_turns = 20
max_usd = 0.6

[budget.judge]
max_turns = 8
max_usd = 0.4
TOML
cd "$DIR"
git add forge.toml && git commit -q -m "smoke: spend caps"
forge config check

bd create --title "Add a slugify function" --silent --assignee Ralph --labels tier:standard \
    --description "Add slugify(text) in a new module slug.py at the project root: lower-case the text, turn each run of characters that are not ASCII letters or digits into one hyphen, and strip hyphens from both ends. Supported input: any str of up to 200 characters. Not in scope: Unicode transliteration." \
    --acceptance "1. slugify('Hello, World!') returns 'hello-world'.
2. slugify('  a  b  ') returns 'a-b'.
3. slugify('') returns ''.
4. Tests for the three cases above are in tests/test_slug.py and pass." >/dev/null
if [ -n "$LOCAL" ]; then
    bd create --title "Add a VERSION constant" --silent --assignee Ralph --labels tier:trivial \
        --description "Add VERSION = '0.1.0' to a new module version.py at the project root." \
        --acceptance "1. version.VERSION == '0.1.0', checked by a test in tests/test_version.py." >/dev/null
fi

echo; echo "== forge doctor =="
forge doctor || true
echo; echo "== forge status =="
forge status

if [ -n "$SETUP_ONLY" ]; then
    echo; echo "Setup only: no session was started. Project: $DIR"
    exit 0
fi

echo; echo "== forge run --once (at most 4 sessions; real model calls start now) =="
forge run --once --max-sessions 4 || echo "forge run exited with $?"

echo; echo "== result =="
forge status
echo; forge stats || true
echo
echo "What to look at:"
echo "  - the bead should be in 'accept' (merged) with slug.py and tests/test_slug.py on main:"
echo "      git -C $DIR log --oneline -5"
echo "  - any tool call the sandbox refused shows up in the session log; search for it with:"
echo "      grep -l -i 'sandbox\\|not permitted\\|permission' $DIR/.forge/logs/*.jsonl"
echo "  - the prompt a session got:   (cd $DIR && $FORGE_REPO/.venv/bin/forge prompt <bead-id>)"
echo "  - the whole event stream:     $DIR/.forge/state/events.jsonl"
echo "Delete $DIR and $DIR-forge when you are done."
