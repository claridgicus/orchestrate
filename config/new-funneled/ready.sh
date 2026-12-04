#!/usr/bin/env bash
# ready.sh [--onto <ref>] [--no-rebase]: take a new-funneled lane to JOB READY. mready runs it for this repo.
# GitHub flow (James 2026-12-03): a lane on a <type>/<slug> branch is handed to mready-app, the generic mready every
# non-manifold repo uses: this repo's checks file (~/.config/orchestrate/new-funneled/checks, through mchecks), the
# review, the push, mgitflow's branch/commit/PR checks, the slug-keyed ready marker, the READY block in the PR, the
# PR marked ready and the orchestrate/ready sign-off. Such a lane lands through mtrain (PR squash-merges).
# A lane on a bare branch (in flight from before GitHub flow) keeps the path below and lands through land.sh:
#   1. refuse a dirty tree, untracked files included, or an unfinished Git operation (mhygiene clean: the same
#      test land.sh applies, so a ready lane is never dropped as dirty); commit first, never stash
#   2. fetch, rebase onto <ref> (default origin/main); stops on conflict and lists the files
#   3. the gate (checks.sh: bun install, bun run check, cfn-lint, actionlint) through mheavy, in the foreground
#   4. the Codex review of the diff (mreview-cache ensure): a P1 blocks; CLEAN or P2-only sticks to the diff, so
#      land.sh never asks again for an unchanged diff
#   5. the READY summary block for the JOB READY report, and (only with no ✗, and only when mreview-cache verdict,
#      read again just before, is CLEAN or P2ONLY; any earlier marker is withdrawn at the start) the ready marker, written exactly
#      as mready writes it: ~/.cache/orchestrate/ready/<branch> = "<HEAD sha> <ref> <date -Is>". The sha is the
#      one the gate passed on; if HEAD moved or the tree changed meanwhile, no marker is written.
# Seams: NF_READY_NO_REVIEW=1 (skip step 4), ORCH_BIN (where mreview-cache lives), NF_CHECKS (checks.sh).
set -uo pipefail
here="$(dirname "$(readlink -f "$0")")"
orch_bin=${ORCH_BIN:-$HOME/.claude/skills/orchestrate/bin}
checks=${NF_CHECKS:-$here/checks.sh}
args=("$@")   # as given, for mready-app
onto=origin/main; rebase=1
while [ $# -gt 0 ]; do case $1 in --onto) onto=$2; shift 2;; --no-rebase) rebase=0; shift;; *) echo "ready: unknown $1" >&2; exit 2;; esac; done
root=$(git rev-parse --show-toplevel) || exit 2
cd "$root" || exit 2
common=$(git rev-parse --path-format=absolute --git-common-dir)
[ "$(basename "$(dirname "$common")")" = new-funneled ] || { echo "ready: not a new-funneled checkout" >&2; exit 2; }
[ "$root" != "$(dirname "$common")" ] || { echo "ready: run it in a lane worktree, not the parent checkout" >&2; exit 2; }
lane_branch=$(git symbolic-ref --short -q HEAD) || { echo "ready: detached HEAD: check out the lane's branch first" >&2; exit 2; }
# A slash branch that isn't <type>/<slug> is neither path: the legacy path is only for bare (slash-free) branches.
typed='^(feat|fix|docs|chore|refactor|test|ci|perf|build|style|revert)/[^/]+$'   # exactly one slug segment
if [[ "$lane_branch" == */* ]] && ! [[ "$lane_branch" =~ $typed ]]; then
  echo "ready: $lane_branch is not <type>/<slug> with a slash-free slug (types: feat fix docs chore refactor test ci perf build style revert): rename the branch" >&2; exit 2
fi
# A typed lane's marker (ready/<slug>, mready-app's) is withdrawn only when it names a commit of this repo: slugs
# are not per repo, and another repo's lane may own that marker.
withdraw_typed() { local m o; m="$HOME/.cache/orchestrate/ready/$("$orch_bin/mslug" "$lane_branch")"
  o=$(awk '{print $1; exit}' "$m" 2>/dev/null) && [ -n "$o" ] && git cat-file -e "$o^{commit}" 2>/dev/null && rm -f "$m"; return 0; }
# After the checkout guards above: only a new-funneled lane worktree is handed over.
if [[ "$lane_branch" =~ $typed ]]; then
  # The same preflight as the legacy path and land.sh/mtrain (untracked files, unfinished Git operations), before
  # mready-app takes its lock or withdraws the old marker.
  if ! "$orch_bin/mhygiene" clean "$root"; then
    # A failed run never leaves an earlier run's marker standing (mready-app would have withdrawn it): mlanes ignores
    # untracked files, so ready/<slug> at this HEAD would still read READY.
    withdraw_typed
    git status --short
    echo "ready: commit your work first (untracked files too: commit, delete or .gitignore them). Never git stash." >&2; exit 1
  fi
  # mready-app sits beside mready (manifold-ready/bin), as mready itself finds it. NF_MREADY_APP: tests.
  app=${NF_MREADY_APP:-}
  if [ -z "$app" ]; then
    m=$(command -v mready 2>/dev/null) && app="$(dirname "$(readlink -f "$m")")/mready-app"
    [ -x "${app:-}" ] || app="$HOME/.claude/skills/manifold-ready/bin/mready-app"
  fi
  [ -x "$app" ] || { withdraw_typed; echo "ready: no mready-app ($app) for this <type>/<slug> lane" >&2; exit 2; }
  exec "$app" "${args[@]}"
fi
# The legacy path's marker: ready/<branch> (a bare branch is its own slug). Any marker from an earlier run is
# withdrawn now, under a per-lane lock held until this run writes its own (or exits): a failing run never leaves
# a marker standing, its own or an overlapping run's.
marker="$HOME/.cache/orchestrate/ready/$lane_branch"
lock="$HOME/.cache/orchestrate/ready-locks/new-funneled.$lane_branch"
mkdir -p "$(dirname "$lock")" && exec 7>"$lock" && flock -n 7 || { echo "ready: another ready.sh is running on this lane (or its lock $lock can't be taken); wait for it" >&2; exit 1; }
# Withdrawn only when it names a commit of this repo: another repo's lane may own a marker by this name.
if o=$(awk '{print $1; exit}' "$marker" 2>/dev/null) && [ -n "$o" ] && git cat-file -e "$o^{commit}" 2>/dev/null; then
  rm -f "$marker" || { echo "ready: could not withdraw the earlier ready marker $marker" >&2; exit 1; }
fi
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
# A rebase would flatten merge commits, dropping a conflict resolution recorded only in the merge: refuse them first.
if [ $rebase = 1 ] && mrg=$(git rev-list --merges "$onto..$lane_branch") && [ -n "$mrg" ]; then
  echo "ready: this lane has merge commit(s) ($(head -c 9 <<<"$mrg")…) over $onto; rebase them out yourself (keeping their resolutions), then: ready.sh --onto $onto --no-rebase" >&2; exit 1
fi
# The rebase rewrites exactly the branch this run was started on, and only while it is still checked out.
[ "$(git symbolic-ref --short -q HEAD)" = "$lane_branch" ] || { echo "ready: the checkout moved off $lane_branch; re-run ready.sh" >&2; exit 1; }
if [ $rebase = 1 ] && ! git rebase "$onto" "$lane_branch" >"$log/rebase" 2>&1; then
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
# The diff of the commit the gate checked ($sha), against the base it was rebased onto; a failed git is a ✗, not "no diff".
elif ! rmb=$(git merge-base "$sha" "$onto") || ! rdiff=$(git diff --name-only "$rmb" "$sha"); then bad "review: no diff against $onto could be taken"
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
# The branch captured at the start: a checkout that moved to another branch (even at the same sha) gets no marker.
[ "$(git symbolic-ref --short -q HEAD)" = "$lane_branch" ] || { echo "ready: NOT ready — the checkout moved off $lane_branch during the checks; re-run ready.sh --no-rebase." >&2; exit 1; }
# The review gate fails closed (2026-12-04: a parse that died on a full /tmp printed "P2 or lower only — lands"
# over three real P1s). Re-read the cached verdict for exactly this commit; only CLEAN or P2ONLY writes a marker.
if [ "${NF_READY_NO_REVIEW:-0}" != 1 ] && [ -n "${rdiff:-}" ]; then
  rv2=$(MREVIEW_BASE=$onto "$orch_bin/mreview-cache" verdict "$root")
  [[ "$rv2" =~ ^(CLEAN|P2ONLY)$ ]] || { echo "ready: NOT ready — the review verdict for ${sha:0:7} reads ${rv2:-nothing} on re-check (only CLEAN or P2ONLY lands); re-run ready.sh --no-rebase." >&2; exit 1; }
fi
# Written whole or not at all (temp + rename): a short write must not leave a marker naming the sha. A directory at
# that path (old branch-keyed markers, ready/fix/…) would swallow the rename, so it must be empty and go first.
[ -d "$marker" ] && { rmdir "$marker" 2>/dev/null || { echo "ready: $marker is a directory; cannot write the marker" >&2; exit 1; }; }
mkdir -p "$(dirname "$marker")" && mt=$(mktemp "$marker.XXXXXX" 2>/dev/null) && echo "$sha $onto $(date -Is)" > "$mt" && mv -f "$mt" "$marker" \
  || { rm -f "${mt:-}"; echo "ready: could not write the ready marker $marker" >&2; exit 1; }
echo "ready: ready. Report JOB READY with this block. Do not push."
