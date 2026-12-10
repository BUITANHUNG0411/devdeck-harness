#!/usr/bin/env bash
# attempt.sh <clone> <cap-seconds> <brief-file> <log> [model]
# Runs one coder attempt in the sandbox; kills the process group if the log stops growing for STALL seconds (default 600).
set -u
W=$1; CAP=$2; B=$3; LOG=$4; M=${5:-opencode/deepseek-v4.1-flash-free}; STALL=${STALL:-600}
R=$(cd "$(dirname "$0")/.." && pwd)
cd "$W" || exit 99
: > "$LOG"
# M=claude-haiku: same argv as ClaudeHaikuAdapter (DESIGN §11.7); stream-json so the stall watchdog sees progress.
if [ "$M" = claude-haiku ]; then
  cmd=(--claude-auth "$W" "$CAP" claude -p "$(cat "$B")" --model haiku --permission-mode acceptEdits
       --tools Read,Edit,Write,Glob,Grep --strict-mcp-config --setting-sources user --output-format stream-json --verbose)
else
  cmd=("$W" "$CAP" opencode run --auto -m "$M" "$(cat "$B")")
fi
setsid systemd-inhibit --what=sleep:idle --why="dh coder attempt" \
  timeout --kill-after=30 $((CAP+60)) "$R/scripts/coder-sandbox.sh" "${cmd[@]}" > "$LOG" 2>&1 &
pid=$!; last=$(stat -c %s "$LOG"); idle=0; outcome=""
while kill -0 $pid 2>/dev/null; do
  sleep 10; now=$(stat -c %s "$LOG")
  if [ "$now" = "$last" ]; then idle=$((idle+10)); else idle=0; last=$now; fi
  if [ $idle -ge $STALL ]; then outcome=STALL; kill -TERM -- -$pid 2>/dev/null; sleep 5; kill -KILL -- -$pid 2>/dev/null; break; fi
done
wait $pid 2>/dev/null; rc=$?
echo "coder_rc=$rc outcome=${outcome:-exited}"
tail -c 500 "$LOG"
echo; echo "--- status:"; "$R/scripts/clone-git.sh" "$W" status --short
echo "--- gate (in sandbox):"; ( "$R/scripts/coder-sandbox.sh" "$W" 600 env PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests 2>&1 | grep -E "^(Ran|OK|FAILED|FAIL:|ERROR:)" )
