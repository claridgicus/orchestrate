#!/usr/bin/env bash
# test_mroute.sh: mroute picks the right variant per repo and installs links safely.
# Runs in a throwaway HOME; touches nothing real. Usage: bash tests/test_mroute.sh
set -eu
SRC=$(readlink -f "$(dirname "$0")/../route/mroute")
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME=$T GIT_CONFIG_GLOBAL=/dev/null
g() { git -c user.email=t@t -c user.name=t "$@"; }
S=$T/.claude/skills; mkdir -p "$S" "$T/.config/orchestrate/edmo" "$T/.local/bin"
fail=0
check() { # name expected actual
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2] got [$3]"; fail=1; fi
}

g init -q "$S/orchestrate"; cd "$S/orchestrate"; mkdir -p bin route; cp "$SRC" route/
printf '#!/bin/sh\necho main-mfoo\n' > bin/mfoo; printf '#!/bin/sh\necho main-mbar\n' > bin/mbar
printf '#!/bin/sh\necho backup\n' > bin/mfoo.bak; chmod +x bin/*
g add -A; g commit -qm init
g worktree add -q "$S/orchestrate-manifold" -b project/manifold
printf '#!/bin/sh\necho manifold-mfoo; mbar\n' > "$S/orchestrate-manifold/bin/mfoo"
g worktree add -q "$S/orchestrate-shopify-build" -b project/shopify-build
printf '#!/bin/sh\necho shopify-mtheme\n' > "$S/orchestrate-shopify-build/bin/mtheme"; chmod +x "$S/orchestrate-shopify-build/bin/mtheme"
echo shopify-build > "$T/.config/orchestrate/edmo/skill"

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
g init -q "$T/code/manifold"; g -C "$T/code/manifold" commit -q --allow-empty -m x
g -C "$T/code/manifold" worktree add -q "$T/code/manifold-lane" -b lane
g init -q "$T/code/edmo"; g init -q "$T/code/metro"
mkdir -p "$T/.cache/orchestrate/merge/manifold" "$T/.cache/orchestrate/leads/manifold/lane"

check "lane worktree → its repo's variant, nested call falls back to main" \
  "manifold-mfoo main-mbar" "$(cd "$T/code/manifold-lane" && mfoo | xargs)"
check "config skill file maps edmo" "main-mfoo" "$(cd "$T/code/edmo" && mfoo)"
check "variant-only command" "shopify-mtheme" "$(cd "$T/code/edmo" && mtheme)"
check "no variant → main" "main-mfoo" "$(cd "$T/code/metro" && mfoo)"
check "missing command → 127" "127" "$(cd "$T/code/metro" && { mtheme >/dev/null 2>&1; echo $?; })"
check "merge cache folder" "manifold-mfoo main-mbar" "$(cd "$T/.cache/orchestrate/merge/manifold" && mfoo | xargs)"
check "lead cache folder" "manifold-mfoo main-mbar" "$(cd "$T/.cache/orchestrate/leads/manifold/lane" && mfoo | xargs)"
check "--repo wins over cwd" "manifold-mfoo main-mbar" "$(cd "$T/code/metro" && mfoo --repo "$T/code/manifold" | xargs)"
check "ORCHESTRATE_REPO" "manifold-mfoo main-mbar" "$(cd /tmp && ORCHESTRATE_REPO=manifold mfoo | xargs)"
check "ORCHESTRATE_SKILL wins" "manifold-mfoo main-mbar" "$(cd "$T/code/edmo" && ORCHESTRATE_SKILL=$S/orchestrate-manifold mfoo | xargs)"
check "path: variant script" "$S/orchestrate-shopify-build/bin/mtheme" "$(cd "$T/code/edmo" && mroute path mtheme)"
check "path: no variant → main" "$S/orchestrate/bin/mbar" "$(cd "$T/code/metro" && mroute path mbar)"
check "path: none → 127" "127" "$(cd "$T/code/metro" && { mroute path mtheme >/dev/null; echo $?; })"
echo main > "$T/.config/orchestrate/edmo/skill"
check "skill file 'main'" "main-mfoo" "$(cd "$T/code/edmo" && mfoo)"

exit $fail
