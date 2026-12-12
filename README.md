# orchestrate

A Claude Code skill that turns one Claude pane into the head of a small software team, running
in herdr terminals. You talk to one orchestrator; it runs the rest:

- **Orchestrator** (your pane, `/orchestrate`): takes your requests, keeps the task list (a
  [Brainz](https://github.com/claridgicus/brainz) vault or another graph db, through its MCP server), launches one lane per
  task, brings you questions and approvals, reports.
- **Lane managers** (one per lane, `mlead`): own a lane until it is live: answer or escalate the
  worker's questions, run an independent test and review, write the report you approve.
- **Workers** (`mjob`): a Claude Code session in its own git worktree and branch, building one change
  and taking it to JOB READY (`mready`).
- **Merge orchestrator** (one per repo, `mmerge`): the only role that lands. It takes approved lanes
  from the merge queue (`mqueue`), lands them in small trains through one merge gate (`mtrain`),
  pushes, and watches the deploy to live.

They talk over a per-repo event bus (`mevent`), and a watchdog (`mwatchdog`) notices anything stuck.
Heavy steps (tests, typechecks, builds) are throttled and pinned to CPU blocks (`mheavy`, `mrun`),
and can run off the machine: on another host on your tailnet (`mhost`) or on short-lived EC2 instances
(`mremote`). `SKILL.md` is the orchestrator's brief; `lead-prompt.md`, `worker-prompt.md` and
`merge-prompt.md` are the other roles'.

## Requirements

- [Claude Code](https://docs.anthropic.com/en/docs/claude-code). For tasks and decisions, connect to
  [Brainz](https://github.com/claridgicus/brainz) (optional) or another graph db through its MCP server
- herdr (`hc` and the herdr app) for terminals, workspaces and worktrees
- git, bash, python3, jq, flock, taskset; bun for JS repos
- `gh` for GitHub repos (pull requests, CI), `glab` for GitLab ones
- Optional: an AWS account (a test account, never production) for `mremote` / `mbrowser`
  (`bin/mremote-setup` creates the bucket, role and security group; set `MREMOTE_ACCOUNT`)
- Optional: an `mready` skill in the style of `atlas-ready` (`~/.claude/skills/atlas-ready`) that takes
  a branch to JOB READY for your repo; without one, repos use their checks file through `mchecks`
  (`config/atlas-ready/mready-app` is the generic version)

## Install

```sh
git clone https://github.com/claridgicus/orchestrate ~/.claude/skills/orchestrate
~/.claude/skills/orchestrate/route/mroute install   # links every m* command into ~/.local/bin
```

Then open a Claude Code pane in a repo and run `/orchestrate`.

## Main commands

| Command | What it does |
|---|---|
| `mjob <task-id> [branch]` | start a worker lane in its own worktree |
| `mlead start <branch>` | start the lane's manager |
| `mmerge start <repo>` | start the repo's merge orchestrator |
| `mqueue`, `mtrain`, `mland` | the merge queue, landing trains, a single landing |
| `mevent`, `minbox`, `mlanes`, `mwatch`, `mwatchdog` | the event bus, inboxes, lane status, watching |
| `mheavy`, `mrun`, `mhost`, `mremote` | throttled heavy steps, here, on a tailnet host or on AWS |
| `mchecks`, `mreview`, `mreview-cache` | a repo's ready checks and an independent review of a lane |
| `msecscan`, `mstandards`, `mretro`, `msweep`, `mdisk` | security scans, standards, retros, cleanup |
| `mroute which <cmd>` | which variant a command runs from here, and why |
| `mrelease build` / `check` / `push` | build this public release from a private main (scrubbed, gated) |

Each script's header comment documents it in full. Tests: `python3 -m unittest discover` in `tests/`,
and `bash tests/test_*.sh`.

## Configuration

Everything machine- or repo-specific lives outside the repo, in `~/.config/orchestrate/`:
`<repo>/checks` (a repo's ready checks), `<repo>/skill` (which variant serves a repo), `hosts`
(tailnet hosts for `mhost`), `lanes-dir` (where lane worktrees go), `mremote.env` (written by
`mremote-setup`), and so on.

## Security model

Read this before you run it. Every session it launches (workers, lane managers, the merge
orchestrator) runs Claude Code with `--dangerously-skip-permissions`, and new lane folders are
marked trusted in `~/.claude.json` (on remote hosts too). Agents can run any command as your user,
with your credentials. Run it only on a machine and accounts you are willing to hand to them,
keep production credentials out of reach, and use a separate AWS test account for `mremote`.

The local guards (`mguard`'s pre-push hook, the `orchestrate/ready` and `orchestrate/gate` commit
statuses) keep well-behaved agents in their lane. They are workflow checks, not security controls:
anything running as your user can get around them.

## Out of scope

Project variants (a branch of this repo per project, installed as `orchestrate-<project>` and picked
by `mroute`) are supported by the router but none are published here.

## License

MIT. See [LICENSE](LICENSE).
