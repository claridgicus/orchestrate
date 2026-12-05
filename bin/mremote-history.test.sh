#!/usr/bin/env bash
# bin/mremote-history.test.sh: mremote's real-history shipping (mremote-history.sh) against scratch repositories —
# the case that failed on the manifold CI gate fleet on 2026-12-05: a branch whose migration step names
# `afterRelease: <commit>` on main, with production running a later main commit. On the instance the gate asks
# `git merge-base --is-ancestor <afterRelease> HEAD` and `… <afterRelease> <deployed>`; both must answer as here.
set -uo pipefail
here="$(dirname "$(readlink -f "$0")")"
. "$here/mremote-history.sh"
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
fails=0
ok() { if "$@" >/dev/null 2>&1; then echo "  ok: ${label}"; else echo "  FAIL: ${label}"; fails=$((fails + 1)); fi; }
not() { ! "$@"; }

# Here: main with a big old file (history we never ship), a side branch merged in, the afterRelease commit, the
# deployed release after it, main's tip, and a branch off main with two commits and a merge of main.
src=$t/src; git init -q -b main "$src"; g() { git -C "$src" "$@"; }
head -c 200000 /dev/urandom > "$src/clip.bin"; g add clip.bin; g commit -qm "old clip"
g rm -q clip.bin; g commit -qm "drop the clip"
g checkout -qb side; echo s > "$src/side.txt"; g add side.txt; g commit -qm side; g checkout -q main
echo a > "$src/a.txt"; g add a.txt; g commit -qm "readonly-mail-proof"; after=$(g rev-parse HEAD)
g merge -q --no-ff side -m "merge side"
echo d > "$src/d.txt"; g add d.txt; g commit -qm "deployed"; deployed=$(g rev-parse HEAD)
echo m > "$src/m.txt"; g add m.txt; g commit -qm "main tip"
g checkout -qb lane
mkdir -p "$src/services/x/src"; echo "afterRelease: \"${after:0:9}\"" > "$src/services/x/src/migrations.ts"; g add .; g commit -qm "feat: step"
g checkout -q main; echo m2 > "$src/m2.txt"; g add m2.txt; g commit -qm "main moves"; g checkout -q lane
g merge -q --no-ff main -m "merge main"
echo l > "$src/l.txt"; g add l.txt; g commit -qm "fix: more"; rev=$(g rev-parse HEAD)
base=$(g merge-base main "$rev")
clip=$(g rev-parse "$(g log --format=%H -1 --diff-filter=A -- clip.bin):clip.bin")

history_pack "$src" "$base" "$rev" "$deployed" > "$t/h.pack" || { echo "FAIL: history_pack"; exit 1; }

check() { # <instance repo>
  local w=$1; i() { git -C "$w" "$@"; }
  label="HEAD is the real commit";                ok test "$(i rev-parse HEAD)" = "$rev"
  label="origin/main is the real merge base";     ok test "$(i rev-parse origin/main)" = "$base"
  label="on the lane's branch";                   ok test "$(i symbolic-ref --short HEAD)" = lane
  label="not shallow";                            ok test "$(i rev-parse --is-shallow-repository)" = false
  label="afterRelease is an ancestor of HEAD";    ok i merge-base --is-ancestor "${after:0:9}" HEAD
  label="afterRelease is in the deployed release"; ok i merge-base --is-ancestor "$after" "$deployed"
  label="HEAD is not in the deployed release";    ok not i merge-base --is-ancestor HEAD "$deployed"
  label="the deployed release's tree is whole";   ok i archive -o /dev/null "$deployed"
  label="the merge base's tree is whole";         ok i archive -o /dev/null origin/main
  label="the branch's diff reads";                ok i diff --name-only origin/main...HEAD
  label="lint:limits' path-limited log reads";    ok i log --format=%H --reverse "$base..HEAD" -- services/x/src/migrations.ts
  label="the history digest matches here";       ok test "$(cd "$w" && git log --reverse --format=%T%n%B origin/main..HEAD | git stripspace | git hash-object --stdin)" \
                                                       = "$(cd "$src" && git log --reverse --format=%T%n%B "$base..$rev" | git stripspace | git hash-object --stdin)"
  label="the old clip did not ship";              ok not i cat-file -e "$clip"
  label="never gc'd";                             ok test "$(i config gc.auto)" = 0
}

echo "a bad revision:"
label="history_pack fails on a revision the repository lacks, without the caller's pipefail"
ok not bash -c '. "$1"; history_pack "$2" "$3" 0123456789abcdef0123456789abcdef01234567 "" > /dev/null' _ "$here/mremote-history.sh" "$src" "$base"
label="… and on a deployed release it lacks"
ok not bash -c '. "$1"; history_pack "$2" "$3" "$4" 0123456789abcdef0123456789abcdef01234567 > /dev/null' _ "$here/mremote-history.sh" "$src" "$base" "$rev"

echo "a fresh instance:"
w=$t/fresh; git init -q "$w"
(cd "$w" && history_receive "$t/h.pack" "$base" "$rev" lane origin/main) || { echo "FAIL: history_receive"; fails=$((fails + 1)); }
check "$w"

echo "an instance an earlier synthetic run left (shallow-grafted release, other refs):"
w=$t/reused; git init -q "$w"
syn=$(git -C "$src" commit-tree "$base^{tree}" -m base </dev/null)
git -C "$src" update-ref refs/tmp/syn "$syn"; git -C "$src" bundle create -q "$t/old.bundle" refs/tmp/syn
git -C "$w" fetch -q "$t/old.bundle" "+refs/tmp/syn:refs/remotes/origin/main"; git -C "$w" checkout -q -B other origin/main
git -C "$w" cat-file -e "$deployed" 2>/dev/null || git -C "$src" rev-list --objects --no-walk "$deployed" | cut -d' ' -f1 | git -C "$src" pack-objects -q --stdout | git -C "$w" index-pack --stdin >/dev/null
echo "$deployed" > "$w/.git/shallow"; git -C "$w" update-ref "refs/mremote/deployed/$deployed" "$deployed"
(cd "$w" && history_receive "$t/h.pack" "$base" "$rev" lane origin/main) || { echo "FAIL: history_receive"; fails=$((fails + 1)); }
check "$w"
label="the earlier run's branch is gone"; ok not git -C "$w" rev-parse --verify -q refs/heads/other

echo "the pack is small: $(wc -c <"$t/h.pack") bytes"
[ "$fails" = 0 ] && echo "mremote-history: all passed" || { echo "mremote-history: $fails failed"; exit 1; }
