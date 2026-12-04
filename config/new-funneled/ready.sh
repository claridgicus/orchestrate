#!/usr/bin/env bash
# ready.sh [--onto <ref>] [--no-rebase]: take a new-funneled lane to JOB READY (mready is manifold-only).
#   1. refuse a dirty tree, untracked files included, or an unfinished Git operation (mhygiene clean: the same
#      test land.sh applies, so a ready lane is never dropped as dirty); commit first, never stash
#   2. fetch, rebase onto <ref> (default origin/main); stops on conflict and lists the files
#   3. the gate (checks.sh: bun install, bun run check, cfn-lint, actionlint) through mheavy, in the foreground
#   4. the Codex review of the diff (mreview-cache ensure): a P1 blocks; CLEAN or P2-only sticks to the diff, so
#      land.sh never asks again for an unchanged diff
#   5. the READY summary block for the JOB READY report, and (only with no ✗, and only when mreview-cache verdict,
#      read again just before, is CLEAN or P2ONLY) the ready marker, written exactly
#      as mready writes it: ~/.cache/orchestrate/ready/<slug> (mslug: fix/x → x; withdrawn at the start of every run) = "<HEAD sha> <ref> <date -Is>". The sha is the
#      one the gate passed on; if HEAD moved or the tree changed meanwhile, no marker is written.
# Seams: NF_READY_NO_REVIEW=1 (skip step 4), ORCH_BIN (where mreview-cache lives), NF_CHECKS (checks.sh).
set -uo pipefail
here="$(dirname "$(readlink -f "$0")")"
orch_bin=${ORCH_BIN:-$HOME/.claude/skills/orchestrate/bin}
checks=${NF_CHECKS:-$here/checks.sh}
onto=origin/main; rebase=1
while [ $# -gt 0 ]; do case $1 in --onto) onto=$2; shift 2;; --no-rebase) rebase=0; shift;; *) echo "ready: unknown $1" >&2; exit 2;; esac; done
root=$(git rev-parse --show-toplevel) || exit 2
cd "$root" || exit 2
common=$(git rev-parse --path-format=absolute --git-common-dir)
[ "$(basename "$(dirname "$common")")" = new-funneled ] || { echo "ready: not a new-funneled checkout" >&2; exit 2; }
[ "$root" != "$(dirname "$common")" ] || { echo "ready: run it in a lane worktree, not the parent checkout" >&2; exit 2; }
# The marker is keyed on the lane slug (mslug: fix/x → ready/x), where mlanes and mwatchdog look for it. Any marker
# from an earlier run is withdrawn now: only a run that passes everything writes one again.
slug=$("$orch_bin/mslug" -C "$root") && [ -n "$slug" ] || { echo "ready: no lane slug for this checkout" >&2; exit 2; }
marker="$HOME/.cache/orchestrate/ready/$slug"
legacy="$HOME/.cache/orchestrate/ready/$(git symbolic-ref --short -q HEAD || echo "$slug")"   # ready.sh's old path
# One run per lane at a time, from withdrawing the marker to writing it: a run that fails never leaves another's.
lock="$HOME/.cache/orchestrate/ready-locks/new-funneled.$slug"
mkdir -p "$(dirname "$lock")" && exec 7>"$lock" && flock -n 7 || { echo "ready: another ready.sh is running on this lane (or its lock $lock can't be taken); wait for it" >&2; exit 1; }
rm -f "$marker" "$legacy" || { echo "ready: could not withdraw the earlier ready marker $marker" >&2; exit 1; }
log=$(mktemp -d) && [ -d "$log" ] || { echo "ready: cannot make a temporary directory (is /tmp full?)" >&2; exit 2; }
# A ✗ is counted as it is recorded (failed), not grepped back out of the list (a grep -q in a pipe can lose).
results=(); failed=0
step() { echo; echo "── ready: $*"; }
ok() { results+=("✓ $*"); }
bad() { results+=("✗ $*"); failed=1; }

step "1/5 clean tree"
if ! "$orch_bin/mhygiene" clean "$root"; then
  git status --short
  echo "ready: commit your work first (untracked files too: commit, delete or .gitignore them). Never git stash." >&2; exit 1
fi

step "2/5 rebase onto $onto"
git fetch -q origin 2>"$log/fetch" || { echo "ready: git fetch origin failed, so $onto may be stale:" >&2; cat "$log/fetch" >&2; exit 1; }
if [ $rebase = 1 ] && ! git rebase "$onto" >"$log/rebase" 2>&1; then
  echo "ready: rebase onto $onto stopped on conflicts in:" >&2
  git diff --name-only --diff-filter=U >&2
  echo "Resolve them keeping both sides' behaviour, git add, git rebase --continue, then: ready.sh --onto $onto --no-rebase" >&2
  exit 1
fi
sha=$(git rev-parse HEAD)   # what every check below vouches for
base=$(git merge-base HEAD "$onto")
ok "on $onto ($(git rev-list --count "$base"..HEAD) commit(s) ahead)"

step "3/5 gate: bun run check, cfn-lint, actionlint"
MHOST=0 MREMOTE=0 mheavy timeout 1800 "$checks" "$root" >"$log/checks" 2>&1 7>&-; rc=$?   # 7>&-: nothing left behind holds the lane lock
sed -n '/^checks summary/,$p' "$log/checks" | sed 's/^/  /'
if [ $rc = 0 ] && grep -qx "nf-gate: all checks passed ($sha)" "$log/checks"; then ok "gate: bun run check, cfn-lint, actionlint"
else
  bad "gate (exit $rc; log $log/checks)"
  grep -E '\(fail\)|error TS|error:|^E[0-9]{4}|\.ya?ml:[0-9]+:[0-9]+:|^[^ ]+\.[a-z]+(:[0-9]+:[0-9]+)? [a-zA-Z/]+ ━|✗' "$log/checks" | grep -v '^  ✗' | head -30 | sed 's/^/    /'
  [ $rc = 124 ] && echo "  (timed out after 1800s)"
fi

step "4/5 Codex review of this branch's diff"
if [ "${NF_READY_NO_REVIEW:-0}" = 1 ]; then ok "review: skipped (NF_READY_NO_REVIEW=1; the landing reviews)"
elif [ $failed = 1 ]; then bad "review: not run until the checks above pass"
elif ! rmb=$(git merge-base HEAD "$onto") || ! rdiff=$(git diff --name-only "$rmb" HEAD); then bad "review: no diff against $onto could be taken"
elif [ -z "$rdiff" ]; then ok "review: no diff against $onto"
else
  echo "  (Codex, up to 30 min; a cached verdict for this diff is reused)"
  # The review and its cache key are against the base the lane was rebased onto (MREVIEW_BASE), as mready's are.
  rv=$(MREVIEW_BASE=$onto "$orch_bin/mreview-cache" ensure "$root" 7>&-); rf=$(MREVIEW_BASE=$onto "$orch_bin/mreview-cache" file "$root")
  case "$rv" in
    CLEAN) ok "review: CLEAN ($rf)" ;;
    P2ONLY) ok "review: P2 or lower only — lands; follow-ups in ~/.cache/orchestrate/followups/ ($rf)" ;;
    P1) bad "review: P1 finding(s) — fix them, commit, re-run ready.sh ($rf)"
        tac "$rf" | awk '/^codex$/{exit} {print}' | tac | grep -vE '^(VERDICT|REVIEWED-|REVIEW-DONE)' | head -60 ;;
    *) bad "review: did not finish ($rv; $rf) — re-run ready.sh --no-rebase" ;;
  esac
fi

step "5/5 summary"
echo "READY CHECK ${sha:0:7} onto $onto"
printf '  %s\n' "${results[@]}"
echo "  logs: $log"
if [ $failed = 1 ]; then echo "ready: NOT ready — fix the ✗ items and re-run (ready.sh --onto $onto --no-rebase)."; exit 1; fi
# The orchestrator's watcher reads this marker, never the pane text: a lane is ready exactly when the marker's
# SHA is the branch's current HEAD. Same path and format as mready's, written only for the sha that was checked.
if [ "$(git rev-parse HEAD)" != "$sha" ] || ! "$orch_bin/mhygiene" clean "$root" 2>/dev/null; then
  echo "ready: NOT ready — HEAD or the tree changed while the checks ran (checked ${sha:0:7}, now $(git rev-parse --short HEAD)); re-run ready.sh --no-rebase." >&2; exit 1
fi
# The review gate fails closed (2026-12-04: a parse that died on a full /tmp printed "P2 or lower only — lands"
# over three real P1s). Re-read the cached verdict for exactly this commit; only CLEAN or P2ONLY writes a marker.
if [ "${NF_READY_NO_REVIEW:-0}" != 1 ] && [ -n "${rdiff:-}" ]; then
  rv2=$(MREVIEW_BASE=$onto "$orch_bin/mreview-cache" verdict "$root")
  [[ "$rv2" =~ ^(CLEAN|P2ONLY)$ ]] || { echo "ready: NOT ready — the review verdict for ${sha:0:7} reads ${rv2:-nothing} on re-check (only CLEAN or P2ONLY lands); re-run ready.sh --no-rebase." >&2; exit 1; }
fi
mkdir -p "$(dirname "$marker")" && echo "$sha $onto $(date -Is)" > "$marker" || { echo "ready: could not write the ready marker $marker" >&2; exit 1; }
echo "ready: ready. Report JOB READY with this block. Do not push."
