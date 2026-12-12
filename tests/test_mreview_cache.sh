#!/usr/bin/env bash
# test_mreview_cache.sh: the review verdict fails closed (2026-12-04: /tmp hit ENOSPC, tac failed while the review
# was parsed, a review holding three [P1]s classified P2ONLY and ready.sh wrote the ready marker).
# Covers mreview-cache verdict/ensure and config/example-app/ready.sh's marker. Runs in a throwaway HOME; touches
# nothing real. Usage: bash tests/test_mreview_cache.sh
set -u
ROOT=$(readlink -f "$(dirname "$0")/..")
MRC=${MRC:-$ROOT/bin/mreview-cache}   # MRC=<path>: test another copy (it needs mslug beside it)
READY=$ROOT/config/example-app/ready.sh
T=$(mktemp -d) && [ -d "$T" ] || { echo "test_mreview_cache: cannot make a temporary directory" >&2; exit 2; }
trap 'chmod -R u+rwx "$T" 2>/dev/null; rm -rf "$T"' EXIT
unset MREVIEW_ENGINE MREVIEW_IF_UNCOVERED MREVIEW_BASE MREVIEW_BIN   # the caller's reviewer settings never leak in
export MREVIEW_ENGINE=codex   # the fakes below are codex transcripts; the default engine (neon) would run the real reviewer
export HOME=$T TMPDIR=$T GIT_CONFIG_GLOBAL=/dev/null GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
fail=0
check() { # name expected actual
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2] got [$3]"; fail=1; fi
}

# A example-app checkout with one lane worktree on a bare branch "lane" (ready.sh's own path; a <type>/<slug> lane is
# handed to mready-app) one commit ahead of origin/main.
git init -q --bare -b main "$T/origin.git"
git init -q -b main "$T/code/example-app"; cd "$T/code/example-app" || exit 1
echo a > a; git add a; git commit -qm init; git remote add origin "$T/origin.git"; git push -q origin main
git fetch -q origin; git remote set-head origin main >/dev/null
lane=$T/code/example-app-lane
git worktree add -q -b lane "$lane" origin/main 2>/dev/null
cd "$lane" || exit 1; echo b > b; git add b; git commit -qm "feat: b"
sha=$(git rev-parse HEAD)
rf=$HOME/.cache/orchestrate/review-lane.md; mkdir -p "$(dirname "$rf")"

# review <kind>: a finished review of this commit. The answer is ~900 KB (as ea-gateway's was), so any parse that
# copies it through a here-document or a temp file needs room in TMPDIR.
review() {
  { echo "user"; echo "prompt mentions [P1] and P0 here"; echo "codex"
    case $1 in
      p1|p1clean) echo "- [P1] the gate fails open"; echo "1. **[P1]** the marker is written anyway" ;;
      p2) echo "- [P2] a nit"; echo "No [P0] or [P1] problems." ;;
    esac
    head -c 900000 /dev/zero | tr '\0' 'x' | fold -w 100
    echo
    case $1 in clean|p1clean) echo "VERDICT: CLEAN" ;; noverdict) ;; *) echo "VERDICT: FINDINGS" ;; esac
    echo "REVIEWED-SHA $sha"; echo "REVIEW-DONE"; } > "$rf"   # the footer, as mreview appends it
}

# A broken toolbox: tac and mktemp that fail, and an unwritable TMPDIR (what a full /tmp looks like to bash).
bad=$T/badbin; mkdir -p "$bad" "$T/fulltmp"
printf '#!/bin/sh\necho "tac: write error: No space left on device" >&2\nexit 1\n' > "$bad/tac"
printf '#!/bin/sh\necho "mktemp: No space left on device" >&2\nexit 1\n' > "$bad/mktemp"
chmod +x "$bad"/*; chmod 555 "$T/fulltmp"
full() { PATH="$bad:$PATH" TMPDIR=$T/fulltmp "$@"; }

# mreview-cache verdict
review p1;    check "P1 review → P1" P1 "$("$MRC" verdict "$lane")"
review p1;    check "P1 review, full TMPDIR and failing tac → P1" P1 "$(full "$MRC" verdict "$lane" 2>/dev/null)"
review p2;    check "P2-only review → P2ONLY" P2ONLY "$("$MRC" verdict "$lane")"
check "P2ONLY writes the follow-ups" yes "$(grep -q '\[P2\] a nit' "$HOME"/.cache/orchestrate/followups/lane-*.md && echo yes)"
check "follow-ups hold the answer only" no "$(grep -q 'prompt mentions' "$HOME"/.cache/orchestrate/followups/lane-*.md && echo yes || echo no)"
rm -rf "$HOME/.cache/orchestrate/followups"
review p2;    check "P2-only, full disk → still P2ONLY" P2ONLY "$(full "$MRC" verdict "$lane" 2>/dev/null)"
check "a follow-ups write that fails leaves no partial file" 0 "$(find "$HOME/.cache/orchestrate/followups" -type f 2>/dev/null | wc -l)"
review clean; check "CLEAN review → CLEAN" CLEAN "$("$MRC" verdict "$lane")"
review noverdict; check "no VERDICT line → ERROR" ERROR "$("$MRC" verdict "$lane")"
review p1clean; check "a leading [P1] beats VERDICT: CLEAN → P1" P1 "$("$MRC" verdict "$lane")"
# A finding tag after a Unicode space (here an en space, U+2002) is still a finding.
{ echo codex; printf '\xe2\x80\xa2\xe2\x80\x82[P1] lost update\n- [P2] nit\n'; echo "VERDICT: FINDINGS"; echo "REVIEWED-SHA $sha"; echo "REVIEW-DONE x"; } > "$rf"
check "•<en space>[P1] → P1" P1 "$("$MRC" verdict "$lane")"
{ echo codex; printf '\r[P1] data loss\n'; echo "VERDICT: FINDINGS"; echo "REVIEWED-SHA $sha"; echo "REVIEW-DONE x"; } > "$rf"
check "<CR>[P1] → P1" P1 "$("$MRC" verdict "$lane")"
# Each Unicode White_Space character before a tag (UTF-8 bytes): U+0085 U+00A0 U+1680 U+2000..U+200A U+2028 U+2029
# U+202F U+205F U+3000.
for u in c285 c2a0 e19a80 e28080 e28081 e28082 e28083 e28084 e28085 e28086 e28087 e28088 e28089 e2808a e280a8 e280a9 e280af e2819f e38080; do
  sp=$(printf '%s' "$u" | sed 's/../\\x&/g')
  { echo codex; printf -- "-${sp}[P1] x\n"; echo "VERDICT: FINDINGS"; echo "REVIEWED-SHA $sha"; echo "REVIEW-DONE x"; } > "$rf"
  [ "$("$MRC" verdict "$lane")" = P1 ] || { echo "FAIL U+$u before [P1] is not P1"; fail=1; }
done
echo "ok   every Unicode space before [P1] → P1 (unless a FAIL line above)"
# An earlier VERDICT (in tool output before the final "codex") does not carry over to an unfinished answer.
{ echo "exec"; echo "VERDICT: CLEAN"; echo "codex"; echo "- [P1] half an answer"; echo "REVIEWED-SHA $sha"; echo "REVIEW-DONE x"; } > "$rf"
check "earlier VERDICT: CLEAN, unfinished final answer → ERROR" ERROR "$("$MRC" verdict "$lane")"
# An "exec" line quoted in a finished answer is the answer's text, not a tool call: its [P1] stands.
{ echo "codex"; echo "- [P1] it runs:"; echo '```'; echo "exec"; echo '```'; echo "VERDICT: FINDINGS"; echo "REVIEWED-SHA $sha"; echo "REVIEW-DONE x"; } > "$rf"
check "a quoted exec line in a P1 answer → P1" P1 "$("$MRC" verdict "$lane")"
# A review cut short after its REVIEWED-SHA line (no REVIEW-DONE at the end) covers nothing.
review clean; sed -i '$d' "$rf"
check "review without REVIEW-DONE at the end → NONE" NONE "$("$MRC" verdict "$lane")"
# A review that records its diff identity covers that diff only, even at the same HEAD.
review clean; sed -i '$i REVIEWED-DIFF 0000000000000000000000000000000000000000' "$rf"
check "REVIEWED-DIFF of another diff, same HEAD → NONE" NONE "$("$MRC" verdict "$lane")"
sed -i "s/^REVIEWED-DIFF 0\{40\}\$/REVIEWED-DIFF $("$MRC" id "$lane")/" "$rf"
check "REVIEWED-DIFF of this diff → CLEAN" CLEAN "$("$MRC" verdict "$lane")"
# Only the footer counts: an identity quoted in the transcript (another review the reviewer read) covers nothing.
review clean; sed -i "1i REVIEWED-DIFF $("$MRC" id "$lane")" "$rf"; sed -i '$d' "$rf"
printf 'REVIEWED-DIFF 0000000000000000000000000000000000000000\nREVIEW-DONE x\n' >> "$rf"
check "REVIEWED-DIFF quoted in the transcript, another in the footer → NONE" NONE "$("$MRC" verdict "$lane")"
realawk=$(command -v awk)   # an awk that dies on the classifier's program only (the patch-id one still runs)
printf '#!/bin/sh\ncase "$*" in *VERDICT*) exit 2 ;; esac\nexec %s "$@"\n' "$realawk" > "$bad/awk"; chmod +x "$bad/awk"
review p2;    check "awk dies → ERROR, not P2ONLY" ERROR "$(PATH="$bad:$PATH" "$MRC" verdict "$lane" 2>/dev/null)"
rm "$bad/awk"
printf '#!/bin/sh\nexit 0\n' > "$T/noop-mreview"; chmod +x "$T/noop-mreview"
if [ "$(id -u)" != 0 ]; then   # root reads a mode-000 file anyway
  review p1; chmod 000 "$rf"
  check "unreadable review → not covered (NONE)" NONE "$("$MRC" verdict "$lane" 2>/dev/null)"
  check "unreadable review → ensure says ERROR" ERROR "$(MREVIEW_BIN=$T/noop-mreview "$MRC" ensure "$lane" 2>/dev/null)"
  chmod 644 "$rf"
else echo "skip unreadable-review checks (running as root)"; fi

# mreview: a Codex run that was killed (timeout 124, a signal) is ERROR, even when the transcript holds an embedded
# answer (a cached review it read: its own "codex" line, then VERDICT: CLEAN); one that finishes is classified.
cb=$T/codexbin; mkdir -p "$cb"
# A codex transcript as codex exec writes it: the reviewer reads an old review (tool output with its own "codex" block
# and VERDICT: CLEAN), and, when it finishes, gives its own final answer, "tokens used", and the answer again.
cat > "$cb/codex" <<'FAKE'
#!/bin/sh
printf 'user\nreview\ncodex\nreading\nexec\ncat old-review.md\ncodex\nall good\nVERDICT: CLEAN\n'
[ "${FAKE_CODEX_RC:-0}" = 0 ] || exit "$FAKE_CODEX_RC"
[ -z "${FAKE_SWITCH_TO:-}" ] || git checkout -q "$FAKE_SWITCH_TO"   # the worktree switches branch mid-review
# FAKE_SEES: a review that must be withdrawn (no identity left) while the review runs (else the answer is a P1 saying so).
if [ -n "${FAKE_SEES:-}" ] && grep -q '^REVIEWED-' "$FAKE_SEES" 2>/dev/null; then FAKE_ANSWER="- [P1] the earlier review was still published"; FAKE_VERDICT=FINDINGS; fi
a="${FAKE_ANSWER:-No findings.}"; v="${FAKE_VERDICT:-CLEAN}"
printf 'codex\n%s\nVERDICT: %s\ntokens used\n1,234\n%s\nVERDICT: %s\n' "$a" "$v" "$a" "$v"
FAKE
chmod +x "$cb/codex"
mr() { (PATH="$cb:$PATH" FAKE_CODEX_RC=$1 "$ROOT/bin/mreview" "$lane" >/dev/null 2>&1); "$MRC" verdict "$lane"; }
check "mreview: codex timed out (124) over an embedded CLEAN → ERROR" ERROR "$(mr 124)"
check "mreview: codex killed (143) → ERROR" ERROR "$(mr 143)"
check "mreview: codex failed (exit 1) → ERROR" ERROR "$(mr 1)"
check "mreview: codex finished → CLEAN" CLEAN "$(mr 0)"
check "mreview: codex finished with a P1 after reading an old CLEAN review → P1" P1 "$(FAKE_ANSWER='- [P1] broken' FAKE_VERDICT=FINDINGS mr 0)"
# While a run is in progress (or after one that died), the withdrawal record reads NONE.
{ printf 'VERDICT: ERROR (withdrawn: a new review of lane started x)\nREVIEW-DONE x\n'; } > "$rf"
check "a withdrawal record → NONE" NONE "$("$MRC" verdict "$lane")"
review clean
check "mreview: the earlier review is withdrawn while a new one runs" CLEAN "$(FAKE_SEES=$rf mr 0)"
check "mreview: publishes whole, leaves no run file" 0 "$(find "$HOME/.cache/orchestrate" -name 'review-*.run.*' | wc -l)"
check "mreview: writes the diff identity" yes "$(grep -q "^REVIEWED-DIFF $("$MRC" id "$lane")$" "$rf" && echo yes)"
# ensure's review stops when, by the time it holds the lane's lock, the diff is covered (verdicts stick).
review p1
check "mreview (from ensure): a covered diff keeps its verdict" P1 "$(PATH="$cb:$PATH" MREVIEW_IF_UNCOVERED=1 "$ROOT/bin/mreview" "$lane" >/dev/null 2>&1; "$MRC" verdict "$lane")"
git -C "$lane" branch -q other-lane "$sha"; review clean
(PATH="$cb:$PATH" FAKE_SWITCH_TO=other-lane "$ROOT/bin/mreview" "$lane" >/dev/null 2>&1); git -C "$lane" checkout -q lane
check "mreview: a worktree that switched branch mid-review publishes nothing for the lane" "NONE no" "$("$MRC" verdict "$lane") $([ -e "$HOME/.cache/orchestrate/review-other-lane.md" ] && echo yes || echo no)"

# ready.sh: the marker is written only for CLEAN or P2ONLY, read again right before it is written.
ob=$T/orchbin; mkdir -p "$ob" "$T/bin"
ln -s "$ROOT/bin/mslug" "$ob/mslug"
printf '#!/bin/sh\n[ -z "$(git -C "$2" status --porcelain --untracked-files=all)" ]\n' > "$ob/mhygiene"
printf '#!/bin/sh\nexec "$@"\n' > "$T/bin/mheavy"
printf '#!/bin/sh\necho "checks summary"\necho "ea-gate: all checks passed ($(git -C "$1" rev-parse HEAD))"\n' > "$T/checks.sh"
# ORCH_BIN's mreview-cache: the real one, with MRC_ENV applied (e.g. the full-disk toolbox) and MRC_ENSURE
# overriding only what ensure answers (to show the re-check, not ensure's word, decides).
cat > "$ob/mreview-cache" <<EOF
#!/usr/bin/env bash
[ "\$1" = ensure ] && [ -n "\${MRC_ENSURE:-}" ] && { echo "\$MRC_ENSURE"; exit 0; }
if [ "\${MRC_FULL:-0}" = 1 ]; then PATH="$bad:\$PATH" TMPDIR=$T/fulltmp exec "$MRC" "\$@"; fi
exec "$MRC" "\$@"
EOF
chmod +x "$ob/mreview-cache" "$ob/mhygiene" "$T/bin/mheavy" "$T/checks.sh"
marker=$HOME/.cache/orchestrate/ready/lane
run_ready() { (cd "$lane" && PATH="$T/bin:$PATH" ORCH_BIN=$ob EA_CHECKS=$T/checks.sh MREVIEW_BIN=$T/noop-mreview "$@" "$READY" --no-rebase >"$T/ready.out" 2>&1); echo $?; }

rm -rf "$HOME/.cache/orchestrate/ready"; review p1
check "ready: P1 review → exit 1" 1 "$(run_ready env)"
check "ready: P1 review → no marker" no "$([ -e "$marker" ] && echo yes || echo no)"

rm -rf "$HOME/.cache/orchestrate/ready"; review p1
check "ready: P1 review on a full disk → exit 1" 1 "$(run_ready env MRC_FULL=1)"
check "ready: P1 review on a full disk → no marker" no "$([ -e "$marker" ] && echo yes || echo no)"

rm -rf "$HOME/.cache/orchestrate/ready"; review p1
check "ready: ensure says P2ONLY, re-check says P1 → exit 1" 1 "$(run_ready env MRC_ENSURE=P2ONLY)"
check "ready: … → no marker" no "$([ -e "$marker" ] && echo yes || echo no)"
check "ready: … → says why" yes "$(grep -q 'reads P1 on re-check' "$T/ready.out" && echo yes)"

rm -rf "$HOME/.cache/orchestrate/ready"; review noverdict
check "ready: ensure says CLEAN, re-check says ERROR → no marker" 1 "$(run_ready env MRC_ENSURE=CLEAN)"

rm -rf "$HOME/.cache/orchestrate/ready"; review p2
check "ready: P2-only review → exit 0" 0 "$(run_ready env)"
check "ready: P2-only review → marker names HEAD" "$sha" "$(cut -d' ' -f1 "$marker" 2>/dev/null)"

# A marker from an earlier passing run is withdrawn when a re-run fails (at the same sha).
review p1
check "ready: re-run at the same sha, now P1 → exit 1" 1 "$(run_ready env)"
check "ready: … → the earlier marker is withdrawn" no "$([ -e "$marker" ] && echo yes || echo no)"

# A full /tmp stops ready.sh before it makes its log dir, after the earlier marker is withdrawn.
echo "$sha origin/main x" > "$marker"; review p2
check "ready: full /tmp → exit 2" 2 "$(run_ready env PATH="$bad:$T/bin:$PATH")"
check "ready: full /tmp → the earlier marker is withdrawn" no "$([ -e "$marker" ] && echo yes || echo no)"

# Two runs on one lane don't overlap: while one holds the lane lock, another stops without touching the marker.
echo "$sha origin/main x" > "$marker"; mkdir -p "$HOME/.cache/orchestrate/ready-locks"
exec 9>"$HOME/.cache/orchestrate/ready-locks/example-app.lane"; flock -n 9
check "ready: another run holds the lane → exit 1" 1 "$(run_ready env)"
check "ready: … → its marker is left to it" yes "$([ -e "$marker" ] && echo yes || echo no)"
exec 9>&-

# A failed fetch stops ready.sh: the base it would check against may be stale.
rm -rf "$HOME/.cache/orchestrate/ready"; review p2; mv "$T/origin.git" "$T/origin.moved"
check "ready: fetch fails → exit 1, no marker" "1 no" "$(run_ready env) $([ -e "$marker" ] && echo yes || echo no)"
mv "$T/origin.moved" "$T/origin.git"

# ready.sh: another repo's marker with this lane's name is not withdrawn (it names no commit here).
mkdir -p "$(dirname "$marker")"; echo "1111111111111111111111111111111111111111 origin/main y" > "$marker"; touch "$lane/stray"
run_ready env >/dev/null
check "ready: another repo's marker by this name is left alone" yes "$([ -e "$marker" ] && echo yes || echo no)"
rm -f "$lane/stray" "$marker"

# ready.sh refuses to rebase away a merge commit (its conflict resolution would be lost).
git -C "$lane" checkout -q -b side origin/main; echo s > "$lane/s"; git -C "$lane" add s; git -C "$lane" commit -qm side
git -C "$lane" checkout -q lane; git -C "$lane" merge -q --no-edit side
out=$(cd "$lane" && PATH="$T/bin:$PATH" ORCH_BIN=$ob EA_CHECKS=$T/checks.sh "$READY" 2>&1); rc=$?
check "ready: a merge commit over the base, with rebase → refused" "1 yes" "$rc $(grep -q 'merge commit' <<<"$out" && echo yes)"
git -C "$lane" reset -q --hard "$sha"

# land.sh: a <type>/<slug> lane lands through mtrain (its PR), never by land.sh's direct push.
git -C "$T/code/example-app" worktree add -q -b feat/typed "$T/code/example-app-typed" origin/main 2>/dev/null
out=$(cd "$T/code/example-app" && PATH="$T/bin:$PATH" LAND_LOCK=$T/land.lock ORCH_BIN=$ob bash "$ROOT/config/example-app/land.sh" "$T/code/example-app-typed" 2>&1); rc=$?
check "land.sh: a typed lane → refused" "1 yes" "$rc $(grep -q 'lands through mtrain' <<<"$out" && echo yes)"

git -C "$lane" checkout -q --detach
out=$(cd "$T/code/example-app" && PATH="$T/bin:$PATH" LAND_LOCK=$T/land.lock ORCH_BIN=$ob bash "$ROOT/config/example-app/land.sh" "$lane@$sha" 2>&1); rc=$?
check "land.sh: a detached lane, even pinned → refused" "1 yes" "$rc $(grep -q 'is detached' <<<"$out" && echo yes)"
git -C "$lane" checkout -q lane

# ready.sh: a typed lane that fails its preflight withdraws the marker mready-app wrote for it.
tl=$T/code/example-app-typed; mkdir -p "$HOME/.cache/orchestrate/ready"; tm=$HOME/.cache/orchestrate/ready/typed
touch "$tl/stray"
echo "$(git -C "$tl" rev-parse HEAD) origin/main y" > "$tm"
(cd "$tl" && PATH="$T/bin:$PATH" ORCH_BIN=$ob EA_MREADY_APP=/bin/false "$READY" --no-rebase >/dev/null 2>&1)
check "ready: typed lane, dirty → its earlier marker is withdrawn" no "$([ -e "$tm" ] && echo yes || echo no)"
echo "1111111111111111111111111111111111111111 origin/main y" > "$tm"   # another repo's lane with the same slug
(cd "$tl" && PATH="$T/bin:$PATH" ORCH_BIN=$ob EA_MREADY_APP=/bin/false "$READY" --no-rebase >/dev/null 2>&1)
check "ready: … → another repo's marker with that slug is left alone" yes "$([ -e "$tm" ] && echo yes || echo no)"
rm -f "$tl/stray"

[ $fail = 0 ] && echo "all passed" || { echo "--- last ready.sh output"; cat "$T/ready.out"; }
exit $fail
