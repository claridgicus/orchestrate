# mremote's real-history shipping (MREMOTE_HISTORY=1), sourced by bin/mremote; bin/mremote-history.test.sh holds it to
# a real repository (2026-12-05, manifold fleet-gate-output).
#
# A gate that reads history must see the commits as they are here: the same ids, main's real tip, the deployed
# releases' real ancestry. A replay onto a synthetic base gave none of that (lint:migrations' `afterRelease` ancestry,
# migration releases' "is it deployed" both failed on the fleet and passed here). Shipping whole history is gigabytes
# (old demo clips), so the pack holds:
#   - every object the branch's commits add (base..head, merge commits included);
#   - the merge base's whole tree, each boundary parent's (a path-limited log diffs against them), and each deployed
#     release's (they are checked out or archived there);
#   - every commit object of base's and the releases' history, without trees: ancestry walks the commit graph only.
# The repository it lands in has commits whose trees are absent, so it is never gc'd (gc.auto 0) and keeps no shallow
# grafts (every commit's parents are there).

# history_pack <repo> <base> <head> <deployed: comma-separated, may be empty>: the pack, on stdout.
history_pack() { (
  # A subshell with its own pipefail: a bad revision fails the pack whatever the caller set (an empty pack is never
  # a pack), and the caller's options stay as they were.
  set -o pipefail
  local repo=$1 base=$2 head=$3 deployed=${4:-} c
  local releases=${deployed//,/ }
  for c in "$base" "$head" $releases; do
    git -C "$repo" cat-file -e "$c^{commit}" 2>/dev/null || { echo "history_pack: no commit $c in $repo" >&2; return 1; }
  done
  {
    git -C "$repo" rev-list --objects "$head" "^$base" || return 1
    git -C "$repo" rev-list --objects --no-walk "$base" || return 1
    # The boundary: every parent of a branch commit outside the branch (the fork point, a merged main's older commit).
    # A path-limited log (lint:limits) diffs each branch commit against its parents, so their trees must be whole.
    local boundary
    boundary=$(git -C "$repo" rev-list --boundary "$head" "^$base" | sed -n 's/^-//p')
    if [ -n "$boundary" ]; then
      # shellcheck disable=SC2086
      git -C "$repo" rev-list --objects --no-walk $boundary || return 1
    fi
    if [ -n "$releases" ]; then
      # shellcheck disable=SC2086
      git -C "$repo" rev-list --objects --no-walk $releases || return 1
    fi
    # shellcheck disable=SC2086
    git -C "$repo" rev-list "$base" $releases || return 1
  } | cut -d' ' -f1 | sort -u | git -C "$repo" pack-objects -q --stdout
) }

# history_receive <pack file> <base> <head> <branch> <dbase>: run in the instance's work repository (cwd), makes it
# hold the pack and point origin/main (and origin/<default branch> when it is another), refs/mremote/head and
# <branch> at the real commits, checked out. Refs of earlier runs (a synthetic base, shallow releases) are dropped
# first, since nothing may point at a commit whose parents are missing once the grafts are gone.
history_receive() {
  local pack=$1 base=$2 head=$3 branch=$4 dbase=${5:-origin/main}
  git config gc.auto 0
  git checkout -q --detach 2>/dev/null
  git for-each-ref --format='%(refname)' | while read -r ref; do git update-ref -d "$ref"; done
  rm -f .git/shallow
  git index-pack --stdin <"$pack" >/dev/null || { echo "mremote: the history pack did not index"; return 1; }
  git cat-file -e "$head^{commit}" && git cat-file -e "$base^{commit}" || { echo "mremote: the history pack lacks $head or $base"; return 1; }
  git update-ref refs/remotes/origin/main "$base"
  [ "$dbase" = origin/main ] || git update-ref "refs/remotes/$dbase" "$base"
  git update-ref refs/mremote/head "$head"
  git checkout -q -f -B "$branch" "$head"
}
