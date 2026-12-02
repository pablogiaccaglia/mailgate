#!/bin/bash
# Time one AppleScript query against Mail with a caller-side limit.
# Usage: spikes/time_query.sh <label> <limit-seconds> <script-file> [args...]
# The script receives the remaining arguments through `on run argv`. Output is cut to 160 characters.
label=$1; limit=$2; file=$3; shift 3
start=$(python3 -c 'import time;print(time.time())')
out=$(perl -e 'alarm shift; exec @ARGV' "$limit" osascript "$file" "$@" 2>&1 | tr '\n' ' ' | cut -c1-160)
end=$(python3 -c 'import time;print(time.time())')
printf '%-40s %7.2fs  %s\n' "$label" "$(echo "$end - $start" | bc)" "$out"
