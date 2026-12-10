#!/usr/bin/env bash
# land.sh <worktree>[@<sha>]…: webapp-next's landing (mtrain is atlas-only). The merge orchestrator's only way
# to land on main. Lanes go in the order given. Each lane lands only at the sha it was approved at: <worktree>@<sha>
# (the merge queue entry's sha), else the sha in its ready marker (~/.cache/orchestrate/ready/<branch>, written by
# ready.sh). A lane whose HEAD is anything else when the train is built is dropped ("HEAD moved"). Bare-branch lanes
# only: a <type>/<slug> lane is refused (it lands through mtrain).
#   1. one landing at a time for this repo (flock); stop on red: if origin/main's latest finished deploy.yml run
#      failed, only lanes whose Brainz task is tagged main-red run (mmain-red; LAND_ALLOW_ON_RED=1 overrides)
#   2. reviews exactly as mtrain: mreview-cache ensure per lane (a lane's ready.sh verdict is reused for an
#      unchanged diff); a P1 (or a review that never finished) drops the lane before the train is built;
#      P2-only lands, its findings in ~/.cache/orchestrate/followups/
#   3. the train: a scratch worktree off origin/main, each lane's commits cherry-picked; a dirty lane, a diff
#      changed since its review, or a conflict drops that lane
#   4. ONE gate on the train tip: checks.sh (bun install, bun run check, cfn-lint, actionlint) through mheavy on
#      the landing block (MHEAVY_LANDING=1). It passes only with its proof line in the log.
#      A failed gate with several lanes: each lane is gated alone on origin/main; the ones that fail alone are
#      dropped and the rest are gated together once more. If none passes alone, nothing is dropped
#      ("unattributed:": main or the gate is broken). Anything still red stops the landing: nothing pushed.
#   5. fast-forward push of the train tip to origin/main (refused if origin/main moved during the gate)
#   6. landing receipts (mhygiene record per lane, then mhygiene sync of the parent checkout)
#   7. hand-off to the deploy: prints the deploy.yml run for the pushed sha and how to watch it to LIVE
#      (Brainz spec-live). land.sh never deploys and never watches the deploy itself.
# Output lines the merge orchestrator watches: "train:", "dropped:", "held:", "unattributed:", "implicated:", "land: …".
# Seams (tests): LAND_DRY_PUSH=1 (everything but the push, receipts and sync), LAND_NO_REVIEW=1, ORCH_BIN, NF_CHECKS,
# GH_BIN, LAND_GATE_TIMEOUT (s, default 1800), LAND_READY_DIR (default ~/.cache/orchestrate/ready), LAND_LOCK.
set -uo pipefail
here="$(dirname "$(readlink -f "$0")")"
orch_bin=${ORCH_BIN:-$HOME/.claude/skills/orchestrate/bin}
checks=${NF_CHECKS:-$here/checks.sh}
gh=${GH_BIN:-gh}
helper="$orch_bin/mhygiene"
[ $# -ge 1 ] || { echo "usage: land.sh <worktree>[@<sha>]…" >&2; exit 2; }
# mtrain's landing lock (`mtrain --lock-path`: webapp-next's own, or the machine-wide one with merge-lock-shared):
# since nf-prflow a typed lane lands through mtrain and a bare one here, and two landings that each passed their gate
# against the same main must never interleave (their combination was never gated).
lock=${LAND_LOCK:-$("$orch_bin/mtrain" --lock-path "${1%@*}")} || { echo "land: cannot find the landing lock for ${1%@*}" >&2; exit 1; }
mkdir -p "$(dirname "$lock")" && exec 8>"$lock" || { echo "land: cannot open the landing lock $lock" >&2; exit 1; }
flock -n 8 || { echo "land: another landing (mtrain or land.sh) is running; waiting for it"; flock 8 || { echo "land: cannot take the landing lock $lock" >&2; exit 1; }; }
# The landing block (24-31). mheavy lets a lane check borrow it while no mtrain runs, so a gate here can wait for
# one borrowed step (its flock sits outside LAND_GATE_TIMEOUT).
export MHEAVY_LANDING=1 MHOST=0 MREMOTE=0
# Reviews are of each lane's diff against origin/main, the base the train cherry-picks from (a caller's MREVIEW_BASE,
# or an origin/HEAD pointing elsewhere, would review a shorter diff than the one that lands).
export MREVIEW_BASE=origin/main

normalized=(); declare -A want=() lbranch=()
for arg in "$@"; do
  wt=${arg%@*}; pin=""; [ "$wt" != "$arg" ] && pin=${arg##*@}
  top=$(git -C "$wt" rev-parse --show-toplevel) || exit 1
  # GitHub flow (nf-prflow): a <type>/<slug> lane lands through its PR (mtrain: orchestrate/gate sign-off, squash
  # merge), never by this script's direct push.
  # Only an attached, slash-free (bare) branch lands here: a detached checkout could be any lane's commit.
  lbr0=$(git -C "$top" symbolic-ref --short -q HEAD) || { echo "land: $arg is detached: check out the lane's branch" >&2; exit 1; }
  if [[ "$lbr0" == */* ]]; then
    echo "land: $arg is on $lbr0: a <type>/<slug> lane lands through mtrain (its PR), not land.sh" >&2; exit 1
  fi
  lbranch[$top]=$lbr0   # verified again right before the push: a lane renamed meanwhile does not land here
  if [ -n "$pin" ]; then
    want[$top]=$(git -C "$top" rev-parse -q --verify "$pin^{commit}") || { echo "land: $arg: no commit $pin in that lane" >&2; exit 1; }
  else
    lbr=$(git -C "$top" symbolic-ref --short -q HEAD || true)
    m="${LAND_READY_DIR:-$HOME/.cache/orchestrate/ready}/$lbr"
    want[$top]=""; [ -n "$lbr" ] && [ -f "$m" ] && want[$top]=$(awk '{print $1; exit}' "$m")
  fi
  normalized+=("$top")
done
set -- "${normalized[@]}"
repo=$(git -C "$1" rev-parse --path-format=absolute --git-common-dir | sed 's#/\.git$##')
[ "$(basename "$repo")" = webapp-next ] || { echo "land: $1 is not a webapp-next lane" >&2; exit 1; }
for wt in "$@"; do
  [ "$(git -C "$wt" rev-parse --path-format=absolute --git-common-dir)" = "$repo/.git" ] || { echo 'land: lanes must share the same parent repository' >&2; exit 1; }
  [ "$wt" != "$repo" ] || { echo "land: $wt is the parent checkout, not a lane" >&2; exit 1; }
done
cd "$repo" || exit 1
git fetch -q origin || exit 1

# 1. Stop on red. webapp-next's deploy.yml jobs: checks / code|infra|image, head, deploy, rerun-guard.
if [ "${LAND_ALLOW_ON_RED:-0}" != 1 ]; then
  st=$(MMAIN_RED_JOBS='^(checks|head|deploy|rerun-guard)' GH_BIN="$gh" "$orch_bin/mmain-red" status "$repo"); rc=$?
  if [ $rc = 1 ]; then
    echo "land: main is red — $st. Only lanes fixing main (Brainz task tagged main-red) run; LAND_ALLOW_ON_RED=1 overrides."
    keep=()
    for wt in "$@"; do
      "$orch_bin/mmain-red" tagged "$wt"; t=$?
      if [ $t = 0 ]; then keep+=("$wt")
      elif [ $t = 1 ]; then echo "held: $(basename "$wt") (main is red and its task is not tagged main-red)"
      else echo "held: $(basename "$wt") (main is red and its Brainz task could not be read)"; fi
    done
    [ ${#keep[@]} -gt 0 ] || { echo "land: nothing to run while main is red" >&2; exit 1; }
    set -- "${keep[@]}"
  elif [ $rc = 2 ]; then echo "land: main's deploy status unknown ($st); running"
  else echo "land: main is $st"
  fi
fi

# 2. Reviews (2026-11-07: a P1 is dropped before the train is built).
if [ "${LAND_NO_REVIEW:-0}" != 1 ]; then
  rlog=$(mktemp)
  # 8>&-: a review helper that outlives this script must not keep the landing lock.
  for wt in "$@"; do echo "$(basename "$wt"): $("$orch_bin/mreview-cache" ensure "$wt" 8>&-)" >>"$rlog" & done; wait
  echo "reviews:"; sed 's/^/  /' "$rlog"
  passing=(); for wt in "$@"; do grep -qE "^$(basename "$wt"): (CLEAN|P2ONLY)$" "$rlog" && passing+=("$wt") || echo "dropped: $(basename "$wt") (review)"; done
  grep -q ': P2ONLY$' "$rlog" && echo "land: P2-only findings land as follow-ups: file each in Brainz from ~/.cache/orchestrate/followups/"
  set -- "${passing[@]}"
  [ $# -gt 0 ] || { echo "land: no lane passed review; nothing to land" >&2; exit 1; }
fi

# 3. The train worktree.
train=$(mktemp -d "$repo-train-XXXXXXXX") || exit 1
br="train-$(basename "$train")"
git worktree add -q -b "$br" "$train" origin/main || exit 1
train_base=$(git -C "$train" rev-parse HEAD)
pushed=0; dry=0
cleanup() {
  cd "$repo" || return
  # Kept for inspection only when it holds something unlanded (a failed gate, a stopped push).
  local empty=0; [ "$(git -C "$train" rev-parse HEAD 2>/dev/null)" = "$train_base" ] && empty=1
  if { [ "$pushed" = 1 ] || [ "$dry" = 1 ] || [ "$empty" = 1 ]; } && "$helper" clean "$train" && git worktree remove "$train"; then
    git branch -D -q "$br"
  else
    echo "land: retained recovery worktree $train ($br); inspect before removal" >&2
  fi
}
trap cleanup EXIT
cd "$train" || exit 1

landed=(); sources=(); paths=()
build_train() { # <worktree>…: the train from train_base with these lanes; sets landed/sources/paths
  git reset -q --hard "$train_base" || return 1
  # Untracked files a failed gate left (fixtures, outputs) must not carry into the next train's gate; ignored ones
  # (node_modules) stay.
  git clean -fdq || return 1
  landed=(); sources=(); paths=()
  local wt name head base commits before v dropped=()
  for wt in "$@"; do
    name=$(basename "$wt"); head=$(git -C "$wt" rev-parse HEAD)
    if [ -z "${want[$wt]:-}" ]; then dropped+=("$name (no approved sha: pass <worktree>@<sha>, or run ready.sh for a ready marker)"); continue; fi
    if [ "$head" != "${want[$wt]}" ]; then dropped+=("$name (HEAD ${head:0:7} moved from the approved ${want[$wt]:0:7})"); continue; fi
    if ! "$helper" clean "$wt" 2>/dev/null; then dropped+=("$name (dirty or unfinished Git operation)"); continue; fi
    if [ "${LAND_NO_REVIEW:-0}" != 1 ]; then
      v=$("$orch_bin/mreview-cache" verdict "$wt")
      [[ "$v" =~ ^(CLEAN|P2ONLY)$ ]] || { dropped+=("$name (diff changed after review)"); continue; }
    fi
    # The verdict read the lane as it is now: it must still be the commit captured above.
    [ "$(git -C "$wt" rev-parse HEAD)" = "$head" ] || { dropped+=("$name (HEAD moved while the train was built)"); continue; }
    base=$(git merge-base "$head" origin/main)
    commits=$(git rev-list --reverse "$base..$head")
    [ -n "$commits" ] || { dropped+=("$name (nothing to land)"); continue; }
    before=$(git rev-parse HEAD)
    # shellcheck disable=SC2086 # one argument per commit
    if git cherry-pick --allow-empty $commits >/dev/null 2>&1; then landed+=("$name"); sources+=("$head"); paths+=("$wt")
    else git cherry-pick --abort >/dev/null 2>&1; git reset -q --hard "$before"; dropped+=("$name (conflict)"); fi
  done
  [ ${#dropped[@]} -gt 0 ] && printf 'dropped: %s\n' "${dropped[@]}"
  [ ${#landed[@]} -gt 0 ]
}

# 4. The gate: run_gate → gate_ok=1|0, its log in $log.
run_gate() {
  local gtip; gtip=$(git rev-parse HEAD); gate_ok=0; gate_tip=""
  log=$(mktemp "${TMPDIR:-/tmp}/land-gate-XXXXXX.log") || { log=/dev/null; echo "land: cannot make the gate log (is /tmp full?)" >&2; return 0; }
  echo "land: gate on ${gtip:0:7} [${landed[*]}] (log $log)"
  # The proof names the train tip, and the gate must leave it as it found it: a check that rewrote a tracked file
  # tested content that is not what would be pushed.
  mheavy timeout "${LAND_GATE_TIMEOUT:-1800}" "$checks" "$PWD" >"$log" 2>&1 8>&- \
    && grep -q "^nf-gate: all checks passed ($gtip)" "$log" && gate_ok=1
  if [ $gate_ok = 1 ] && { [ "$(git rev-parse HEAD)" != "$gtip" ] || ! gst=$(git status --porcelain --untracked-files=no) || [ -n "$gst" ]; }; then
    gate_ok=0; echo "  ✗ the gate changed the train (HEAD or tracked files moved from ${gtip:0:7}); not pushed" | tee -a "$log"
  fi
  [ $gate_ok = 1 ] && gate_tip=$gtip   # the one commit a push may carry
  sed -n '/^checks summary/,/^nf-gate/p' "$log" | grep -E '^  [✓✗]' | sed 's/^/  /'
  [ $gate_ok = 1 ] || [ -n "$(sed -n '/^checks summary/p' "$log")" ] || tail -5 "$log" | sed 's/^/  /'
  return 0
}
first_failure() { # one line naming what failed in $log
  grep -m1 -E '\(fail\)|error TS|^E[0-9]{4}|\.ya?ml:[0-9]+:[0-9]+:|^[^ ]+\.[a-z]+(:[0-9]+:[0-9]+)? [a-zA-Z/]+ ━' "$log" || grep -m1 -E '^  ✗' "$log" || echo "no passing gate run (log $log)"
}

build_train "$@" || { echo "land: nothing left to land" >&2; exit 1; }
echo "train: ${landed[*]}"
run_gate
if [ $gate_ok = 0 ]; then
  if [ ${#landed[@]} -eq 1 ]; then
    echo "dropped: ${landed[0]} (gate: $(first_failure | cut -c1-200); log $log)"
    echo "land: gate FAILED, nothing pushed (log $log)" >&2; exit 1
  fi
  echo "land: the gate failed with ${#landed[@]} lanes; gating each alone on origin/main"
  all=("${paths[@]}"); keep=(); failed_alone=()
  for wt in "${all[@]}"; do
    build_train "$wt" || continue   # dropped (printed): it moved or got dirty since the first build
    run_gate
    if [ $gate_ok = 1 ]; then keep+=("$wt")
    else failed_alone+=("$(basename "$wt") (gate alone: $(first_failure | cut -c1-200); log $log)"); fi
  done
  if [ ${#keep[@]} -eq 0 ]; then
    # Not one lane passes alone on origin/main: main or the gate is broken. Drop nobody.
    [ ${#failed_alone[@]} -gt 0 ] && printf 'unattributed: %s\n' "${failed_alone[@]}"
    echo "land: no lane passes the gate alone on origin/main (main red or the gate broken?); nothing dropped, nothing pushed" >&2; exit 1
  fi
  [ ${#failed_alone[@]} -gt 0 ] && printf 'dropped: %s\n' "${failed_alone[@]}"
  if [ ${#failed_alone[@]} -eq 0 ] && [ ${#keep[@]} -eq ${#all[@]} ]; then
    echo "implicated: $(for wt in "${all[@]}"; do basename "$wt"; done | paste -sd' ') (each passes alone; they fail together)"
    echo "land: every lane passes alone but they fail together; nothing pushed. Land them one at a time." >&2; exit 1
  fi
  build_train "${keep[@]}" || { echo "land: rebuilding the train failed; nothing pushed" >&2; exit 1; }
  echo "train: ${landed[*]}"
  # Gated again even for one lane: the push carries exactly the commit the last passing gate ran on.
  run_gate
  [ $gate_ok = 1 ] || { echo "implicated: ${landed[*]} (gate: $(first_failure | cut -c1-200))"; echo "land: gate FAILED again after dropping the failing lanes; nothing pushed (log $log)" >&2; exit 1; }
fi

tip=$gate_tip
[ -n "$tip" ] && [ "$(git rev-parse HEAD)" = "$tip" ] || { echo "land: the train moved after its gate passed (gated ${tip:0:7}); nothing pushed" >&2; exit 1; }

# 5. Fast-forward push.
git fetch -q origin || exit 1
git merge-base --is-ancestor origin/main HEAD || { echo "land: origin/main moved during the gate; re-run" >&2; exit 1; }
# The review gate, read once more right before the push and after the fetch (2026-12-04: a verdict parse failed open
# on a full /tmp): each lane's cached verdict must still be CLEAN or P2ONLY, at the commit the gate ran on.
if [ "${LAND_NO_REVIEW:-0}" != 1 ]; then
  for i in "${!paths[@]}"; do
    v=$("$orch_bin/mreview-cache" verdict "${paths[$i]}"); h=$(git -C "${paths[$i]}" rev-parse HEAD)
    b=$(git -C "${paths[$i]}" symbolic-ref --short -q HEAD || true)
    [[ "$v" =~ ^(CLEAN|P2ONLY)$ ]] && [ "$h" = "${sources[$i]}" ] && [ "$b" = "${lbranch[${paths[$i]}]:-}" ] \
      || { echo "land: ${landed[$i]}'s review reads ${v:-nothing} at landing (HEAD ${h:0:7} on ${b:-detached}, gated ${sources[$i]:0:7} on ${lbranch[${paths[$i]}]:-?}); nothing pushed" >&2; exit 1; }
  done
fi
if [ "${LAND_DRY_PUSH:-0}" = 1 ]; then echo "land: would push $(git rev-parse --short HEAD) to origin/main: ${landed[*]} (dry run: no push, receipts or sync)"; dry=1; exit 0; fi
ORCHESTRATE_LAND=1 taskset -c 0-7 git push -q origin "$tip:refs/heads/main" || { echo "land: push refused; nothing landed" >&2; exit 1; }
pushed=1
echo "land: pushed $(git rev-parse --short HEAD): ${landed[*]}"

# 6. Receipts.
receipt_failed=0
for i in "${!paths[@]}"; do "$helper" record "${paths[$i]}" --source "${sources[$i]}" --landed "$tip" || receipt_failed=1; done
"$helper" sync "$repo" || echo 'land: PUSH SUCCEEDED; parent sync blocked (see reason above)' >&2
[ "$receipt_failed" = 0 ] || echo 'land: PUSH SUCCEEDED but receipt recording failed; retain lanes and recover receipts before cleanup' >&2
exec 8>&-   # the landing is done: release the lock before the deploy lookup

# 7. Hand-off to the deploy (deploy.yml on push to main; Brainz spec-live).
run=""
for _ in $(seq 1 12); do
  run=$(cd "$repo" && timeout 30 "$gh" run list --workflow deploy.yml --commit "$tip" --limit 1 --json databaseId,url --jq '.[0] | "\(.databaseId) \(.url)"' 2>/dev/null) && [ -n "$run" ] && break
  run=""; sleep 10
done
if [ -n "$run" ]; then echo "land: deploy run $run for $(git rev-parse --short HEAD)"
else echo "land: deploy run for $(git rev-parse --short HEAD) not listed yet: gh run list --workflow deploy.yml --commit $tip"; fi
echo "land: watch it to LIVE (Brainz spec-live): gh run watch <id> --exit-status, then confirm its deploy job ran (not skipped) and /health answers $tip"
[ "$receipt_failed" = 0 ] || exit 1
