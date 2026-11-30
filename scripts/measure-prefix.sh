#!/bin/sh
# Measure the fixed prompt a Claude Code session pays before it does any work.
# It starts real one-turn sessions on Haiku (a cent or two each), so only you
# run it; the tests never do.
#
#   scripts/measure-prefix.sh            every flag set below
#   scripts/measure-prefix.sh lean       only the sets whose name contains "lean"
#   MEASURE_MODEL=claude-sonnet-5-5 scripts/measure-prefix.sh
#
# For each flag set it prints the tokens of the first request: written to the
# cache, read from the cache, and plain input. Their sum is the fixed prompt.
# Sets run in one scratch directory, so a later set can read what an earlier
# one cached; the sum is what to compare.
set -eu

MODEL="${MEASURE_MODEL:-claude-haiku-5-5}"
ONLY="${1:-}"
DIR="$(mktemp -d "${TMPDIR:-/tmp}/forge-prefix.XXXXXX")"
trap 'rm -rf "$DIR"' EXIT
git -C "$DIR" init -q -b main
printf '{"disableAllHooks": true}\n' > "$DIR/settings.json"
printf 'You rule on review findings. Answer briefly.\n' > "$DIR/system.md"

CODER_TOOLS="Bash,Read,Edit,Write,Glob,Grep"
REVIEW_TOOLS="Bash,Read,Glob,Grep"

run() {
    name="$1"; shift
    case "$name" in *"$ONLY"*) ;; *) return 0 ;; esac
    out="$DIR/$name.jsonl"
    # shellcheck disable=SC2086
    (cd "$DIR" && env $ENVS claude -p "Reply with the single word ok." --model "$MODEL" \
        --permission-mode bypassPermissions --verbose --output-format stream-json \
        --max-turns 1 --settings "$DIR/settings.json" --setting-sources user \
        --strict-mcp-config "$@" < /dev/null > "$out" 2> "$DIR/$name.err") || true
    python3 - "$name" "$out" <<'PY'
import json, sys
name, path = sys.argv[1], sys.argv[2]
usage, tools, cost = {}, None, None
for line in open(path):
    try:
        row = json.loads(line)
    except ValueError:
        continue
    if row.get("type") == "system" and row.get("subtype") == "init":
        tools = len(row.get("tools") or [])
    if row.get("type") == "assistant" and not usage:
        usage = (row.get("message") or {}).get("usage") or {}
    if row.get("type") == "result":
        cost = row.get("total_cost_usd")
        usage = usage or row.get("usage") or {}
write = usage.get("cache_creation_input_tokens") or 0
read = usage.get("cache_read_input_tokens") or 0
plain = usage.get("input_tokens") or 0
if not usage:
    print(f"{name:34} no usage reported (see the .err file while the script runs)")
else:
    print(f"{name:34} total {write + read + plain:>6}  write {write:>6}  read {read:>6}  "
          f"input {plain:>5}  tools {tools}  ${cost or 0:.4f}")
PY
}

echo "model: $MODEL"
ENVS=""
run "today"                 --disallowedTools ScheduleWakeup CronCreate RemoteTrigger SendMessage PushNotification DesignSync
run "tools-coder"           --tools "$CODER_TOOLS"
run "no-slash"              --disable-slash-commands
run "lean-coder"            --tools "$CODER_TOOLS" --disable-slash-commands
run "lean-coder-static"     --tools "$CODER_TOOLS" --disable-slash-commands --exclude-dynamic-system-prompt-sections
ENVS="CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1 CLAUDE_CODE_DISABLE_AUTO_MEMORY=1"
run "lean-coder-static-env" --tools "$CODER_TOOLS" --disable-slash-commands --exclude-dynamic-system-prompt-sections
run "lean-reviewer"         --tools "$REVIEW_TOOLS" --disable-slash-commands --exclude-dynamic-system-prompt-sections
run "lean-no-tools"         --tools "" --disable-slash-commands --exclude-dynamic-system-prompt-sections
run "lean-judge"            --tools "" --disable-slash-commands --system-prompt-file "$DIR/system.md"
run "lean-judge-schema"     --tools "" --disable-slash-commands --system-prompt-file "$DIR/system.md" \
    --json-schema '{"type":"object","properties":{"answer":{"type":"string"}},"required":["answer"]}'
