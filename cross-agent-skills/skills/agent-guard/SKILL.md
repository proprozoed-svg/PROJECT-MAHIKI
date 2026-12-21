---
name: agent-guard
description: Use before shell commands that could discard uncommitted work (git reset --hard, git restore, git clean, rm -rf, find -delete), and to snapshot or restore a repo's uncommitted changes.
---

# agent-guard

Coding agents have wiped uncommitted work with `git restore`, `git reset --hard`, `git clean` and `rm -rf`. This skill makes those steps check-first and recoverable.

## Before a risky task
1. Run `agent-guard snapshot --label <short-task-name>`. It saves tracked changes and untracked files under `.git/agent-guard/`, so the worktree stays clean.
2. Note the snapshot name it prints.

## Before any discard-type command
1. Run `agent-guard check -- <the exact command>`.
2. Exit 0: go ahead.
3. Exit 2: stop and ask the user. Do not work around it (for example by splitting the command or using another tool to do the same thing).
4. If the user approves one rule, they run it themselves: `AGENT_GUARD_ALLOW=<rule-id> <command>`.

## If work was lost
1. `agent-guard list` shows snapshots, newest last.
2. `agent-guard restore` restores the newest one. Pass a name to pick another. Existing untracked files are never overwritten unless `--force` is given.

## Claude Code hook (automatic)
Add the hook from `docs/INSTALL.md`. Then every Bash tool call is checked before it runs, and a blocked call saves a snapshot first.
