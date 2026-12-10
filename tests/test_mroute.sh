#!/usr/bin/env bash
# test_mroute.sh: mroute picks the right variant per repo and installs links safely.
# Runs in a throwaway HOME; touches nothing real. Usage: bash tests/test_mroute.sh
set -eu
SRC=$(readlink -f "$(dirname "$0")/../route/mroute")
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME=$T TMPDIR=$T GIT_CONFIG_GLOBAL=/dev/null
g() { git -c user.email=t@t -c user.name=t "$@"; }
S=$T/.claude/skills; mkdir -p "$S" "$T/.config/orchestrate/acme" "$T/.local/bin"
fail=0
check() { # name expected actual
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2] got [$3]"; fail=1; fi
}

g init -q "$S/orchestrate"; cd "$S/orchestrate"; mkdir -p bin route; cp "$SRC" route/
printf '#!/bin/sh\necho main-mfoo\n' > bin/mfoo; printf '#!/bin/sh\necho main-mbar\n' > bin/mbar
printf '#!/bin/sh\necho backup\n' > bin/mfoo.bak; chmod +x bin/*
g add -A; g commit -qm init
g worktree add -q "$S/orchestrate-atlas" -b project/atlas
printf '#!/bin/sh\necho atlas-mfoo; mbar\n' > "$S/orchestrate-atlas/bin/mfoo"
g worktree add -q "$S/orchestrate-shopify-build" -b project/shopify-build
printf '#!/bin/sh\necho shopify-mtheme\n' > "$S/orchestrate-shopify-build/bin/mtheme"; chmod +x "$S/orchestrate-shopify-build/bin/mtheme"
echo shopify-build > "$T/.config/orchestrate/acme/skill"

# install: regular files and foreign links are kept; old direct skill links are replaced
echo keep > "$T/.local/bin/mbar"
ln -s /elsewhere "$T/.local/bin/mready"
ln -s "$S/orchestrate/bin/mfoo" "$T/.local/bin/mfoo"
"$S/orchestrate/route/mroute" install >/dev/null 2>&1
check "regular file kept" "keep" "$(cat "$T/.local/bin/mbar")"
check "foreign link kept" "/elsewhere" "$(readlink "$T/.local/bin/mready")"
check "old skill link replaced" "$S/orchestrate/route/mroute" "$(readlink "$T/.local/bin/mfoo")"
check "variant-only command linked" "$S/orchestrate/route/mroute" "$(readlink "$T/.local/bin/mtheme")"
check "mroute linked" "$S/orchestrate/route/mroute" "$(readlink "$T/.local/bin/mroute")"
check ".bak not linked" "no" "$([ -e "$T/.local/bin/mfoo.bak" ] && echo yes || echo no)"
rm "$T/.local/bin/mbar"; "$S/orchestrate/route/mroute" install >/dev/null 2>&1
export PATH="$T/.local/bin:$PATH"

mkdir -p "$T/code"
g init -q "$T/code/atlas"; g -C "$T/code/atlas" commit -q --allow-empty -m x
g -C "$T/code/atlas" worktree add -q "$T/code/atlas-lane" -b lane
g init -q "$T/code/acme"; g init -q "$T/code/viz-app"
mkdir -p "$T/.cache/orchestrate/merge/atlas" "$T/.cache/orchestrate/leads/atlas/lane"

check "lane worktree → its repo's variant, nested call falls back to main" \
  "atlas-mfoo main-mbar" "$(cd "$T/code/atlas-lane" && mfoo | xargs)"
check "config skill file maps acme" "main-mfoo" "$(cd "$T/code/acme" && mfoo)"
check "variant-only command" "shopify-mtheme" "$(cd "$T/code/acme" && mtheme)"
check "no variant → main" "main-mfoo" "$(cd "$T/code/viz-app" && mfoo)"
check "missing command → 127" "127" "$(cd "$T/code/viz-app" && { mtheme >/dev/null 2>&1; echo $?; })"
check "merge cache folder" "atlas-mfoo main-mbar" "$(cd "$T/.cache/orchestrate/merge/atlas" && mfoo | xargs)"
check "lead cache folder" "atlas-mfoo main-mbar" "$(cd "$T/.cache/orchestrate/leads/atlas/lane" && mfoo | xargs)"
check "--repo wins over cwd" "atlas-mfoo main-mbar" "$(cd "$T/code/viz-app" && mfoo --repo "$T/code/atlas" | xargs)"
check "ORCHESTRATE_REPO" "atlas-mfoo main-mbar" "$(cd /tmp && ORCHESTRATE_REPO=atlas mfoo | xargs)"
check "ORCHESTRATE_SKILL wins" "atlas-mfoo main-mbar" "$(cd "$T/code/acme" && ORCHESTRATE_SKILL=$S/orchestrate-atlas mfoo | xargs)"
check "path: variant script" "$S/orchestrate-shopify-build/bin/mtheme" "$(cd "$T/code/acme" && mroute path mtheme)"
check "path: no variant → main" "$S/orchestrate/bin/mbar" "$(cd "$T/code/viz-app" && mroute path mbar)"
check "path: none → 127" "127" "$(cd "$T/code/viz-app" && { mroute path mtheme >/dev/null; echo $?; })"
echo main > "$T/.config/orchestrate/acme/skill"
check "skill file 'main'" "main-mfoo" "$(cd "$T/code/acme" && mfoo)"

# temp files go to a pruned folder on disk, not RAM-backed /tmp (2026-12-06)
printf '#!/bin/sh\necho "$TMPDIR"\n' > "$S/orchestrate/bin/mtmp"; chmod +x "$S/orchestrate/bin/mtmp"; ln -sf "$S/orchestrate/route/mroute" "$T/.local/bin/mtmp"
TD=$T/.cache/orchestrate/tmp; mkdir -p "$TD/old" "$TD/new"; touch -d '3 days ago' "$TD/old"; rm -f "$TD/.pruned"
check "TMPDIR is the orchestrate folder" "$TD" "$(cd "$T/code/atlas" && unset ORCHESTRATE_TMPDIR && mtmp)"
for i in $(seq 1 20); do [ -e "$TD/old" ] || break; sleep 0.1; done
check "entries older than 2 days pruned" "no" "$([ -e "$TD/old" ] && echo yes || echo no)"
check "recent entries kept" "yes" "$([ -e "$TD/new" ] && echo yes || echo no)"
check "a nested call keeps its caller's TMPDIR" "/elsewhere" "$(cd "$T/code/atlas" && ORCHESTRATE_TMPDIR=/elsewhere TMPDIR=/elsewhere mtmp)"

exit $fail
