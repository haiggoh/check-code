#!/bin/sh
# bin/door-kit — shim to the door-kit tool (its source lives in run-to-completion), resolved
# at call time so this repo never carries a drifting second copy. rtc-ship's "door-kit check"
# gate runs `bin/door-kit check .` from the repo root when lib/door/door-kit.json exists.
# Canonical copy: run-to-completion install/door-kit-shim.sh — copy it verbatim, never edit.
# shellcheck shell=sh
#
# It execs the first door-kit on PATH that is NOT a shim: it skips its own directory and any
# file carrying the marker line above ("shim to the door-kit tool"), which every shim — old and
# new — has and the real tool never does. A bare `exec door-kit` re-exec'd ITSELF forever when a
# shim came first on PATH (2026-12-13: a ship gate spun 17 min). None found: exit 127, one line.
#
# -h/--help is forwarded: the tool owns its parser and prints its own usage (shim contract,
# install/shim-template.sh); unknown flags exit 2 from the tool itself.
set -u
set -f                                  # PATH entries are split, never globbed
marker='shim to the door-kit tool'
self_dir=$(cd -P "$(dirname "$0")" 2>/dev/null && pwd)
real=''
old_ifs=$IFS; IFS=:
for d in $PATH; do
  [ -n "$d" ] || d=.
  c="$d/door-kit"
  [ -f "$c" ] && [ -x "$c" ] || continue
  [ "$(cd -P "$d" 2>/dev/null && pwd)" = "$self_dir" ] && continue
  grep -qF "$marker" "$c" 2>/dev/null && continue
  real=$c; break
done
IFS=$old_ifs
if [ -z "$real" ]; then
  printf '%s\n' "door-kit shim: no real door-kit on PATH (only shims) — put run-to-completion's bin/ on PATH, e.g. PATH=<run-to-completion>/bin:\$PATH" >&2
  exit 127
fi
exec "$real" "$@"
