# orchestrate: foundation and project variants

`main` is the foundation orchestrator. Each project that needs changes to it gets a branch,
checked out as its own Claude Code skill next to this one:

| Branch | Skill directory | Slash command | Repos |
|---|---|---|---|
| `main` | `~/.claude/skills/orchestrate` | `/orchestrate` | any repo without a variant |
| `project/manifold` | `orchestrate-manifold` | `/orchestrate-manifold` | manifold |
| `project/metro` | `orchestrate-metro` | `/orchestrate-metro` | metro |
| `project/getfunneled` | `orchestrate-getfunneled` | `/orchestrate-getfunneled` | getfunneled (v3) |
| `project/new-funneled` | `orchestrate-new-funneled` | `/orchestrate-new-funneled` | new-funneled |
| `project/pitching-sites` | `orchestrate-pitching-sites` | `/orchestrate-pitching-sites` | pitching-sites |
| `project/shopify-build` | `orchestrate-shopify-build` | `/orchestrate-shopify-build` | Shopify builds (edmo, warranbrooke, cormie; mapped by `~/.config/orchestrate/<repo>/skill`) |

Every checkout is a `git worktree` of the same repo (`~/.claude/skills/orchestrate/.git`;
origin `~/code/orchestrate.git`), so `git log project/metro` is the history of the metro
orchestrator, and `git diff main project/metro` is everything metro does differently.

## How commands find their variant

Every `m*` command in `~/.local/bin` is a symlink to `route/mroute` in this checkout. mroute
picks the variant, first match wins:

1. `$ORCHESTRATE_SKILL` (mroute exports it, so nested calls stay in one variant)
2. the repo: `--repo PATH` in the arguments, `$ORCHESTRATE_REPO`, the cwd's repo (a lane
   worktree counts as its parent repo), or a `~/.cache/orchestrate/<role>/<repo>/` cwd.
   `~/.config/orchestrate/<repo>/skill` (one word: a variant, or `main`) maps it, otherwise
   `orchestrate-<repo>` when that skill exists
3. main

It runs the variant's `bin/<cmd>`, or main's when the variant has none. The launchers
(`mjob`, `mlead`, `mmerge`) find their prompts next to the script that runs, so a variant's
workers, lane managers and merge orchestrator get that variant's briefs.

```sh
mroute which mtrain          # what would run from here, and why
mroute variants              # the variant checkouts
mroute install               # (re)link every command; run after adding a command or a variant
bash tests/test_mroute.sh    # the router's tests
bash tests/test_mreview_cache.sh  # the review verdict fails closed (a full /tmp is ERROR, never P2ONLY)
bash tests/test_mreview_cache.sh  # the review verdict fails closed (a full /tmp is ERROR, never P2ONLY)
```

Not routed: the `mwatchdog` systemd timer runs with no repo, so it always uses main; the Mac
(`mlanehost-sync`) has main only.

## Working on it

- A change every project needs: commit on `main`, then merge it into each project branch:
  ```sh
  for v in $(git for-each-ref --format='%(refname:short)' refs/heads/project/); do
    git -C ~/.claude/skills/orchestrate-${v#project/} merge --no-edit main
  done
  ```
- A change for one project: commit on its branch, in its skill directory.
- A project tweak that turns out to be general: cherry-pick it onto `main`, then merge as above.
- New variant `<v>`:
  ```sh
  git branch project/<v> main
  git worktree add ~/.claude/skills/orchestrate-<v> project/<v>
  # set name: orchestrate-<v> and a repo-specific description in its SKILL.md frontmatter
  mroute install
  ```
- Push branches to `origin` to keep the history: `git push origin main 'refs/heads/project/*:refs/heads/project/*'`.

Secrets and machine-specific settings stay in `~/.config/orchestrate/<repo>/`, outside git.
