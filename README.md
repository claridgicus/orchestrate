# Orchestrate

Orchestrate is a Claude Code skill for coordinating parallel work in a Git repository. Each task gets a Git worktree and a worker. A lane manager follows the task through testing and review, and a merge coordinator lands approved changes.

## Install the skill

On Linux, with Git and Bash installed, clone the skill into the directory Claude Code uses for personal skills. Install the command links and add their directory to your shell's search path.

```sh
git clone https://github.com/claridgicus/orchestrate.git ~/.claude/skills/orchestrate
~/.claude/skills/orchestrate/route/mroute install
export PATH="$HOME/.local/bin:$PATH"
```

## Check the installation

From the Git repository you want to work on, check which worker launcher the router will use. This prints the selected skill directory and script path without starting a worker.

```sh
mroute which mjob
```

To run the router's self-test, run these commands from the skill checkout.

```sh
cd ~/.claude/skills/orchestrate
bash tests/test_mroute.sh
```

## Start a session

The full workflow uses herdr for terminal panes, Claude Code for workers and Brainz for task tracking. Configure these integrations for your environment before launching a lane. Keep credentials in local configuration outside the checkout.

Open Claude Code in the target repository inside a herdr pane, invoke `/orchestrate`, and describe the task and how you will judge it complete. The [skill instructions](SKILL.md) describe how the coordinator launches workers, handles questions, requests reviews and queues approved changes for merge.
