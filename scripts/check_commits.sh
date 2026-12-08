#!/bin/sh
# Replay `make check` at every commit in BASE..HEAD (default origin/main..HEAD), so no commit in a
# branch's history is broken even if a later commit repairs it. Leaves the working tree as found.
set -eu
BASE="${1:-origin/main}"
PYTHON="${PYTHON:-python3}"
if [ -n "$(git status --porcelain)" ]; then
  echo "working tree is not clean; commit or stash first" >&2
  exit 1
fi
GIT_SEQUENCE_EDITOR=true git rebase -q -x "make -s check PYTHON=$PYTHON BASE=$BASE >/dev/null && git log -1 --format='PASS %h %s'" "$BASE"
