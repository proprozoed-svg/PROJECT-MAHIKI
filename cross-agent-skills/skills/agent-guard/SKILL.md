---
name: agent-guard
description: Use before shell commands that could discard uncommitted work or delete files (git reset --hard, git restore, git clean, rm -rf, find -delete, cleanup scripts), and to back up or restore files and a repo's uncommitted changes.
---

# agent-guard

Coding agents have wiped uncommitted work with `git restore`, `git reset --hard`, `git clean`, `rm -rf`, and cleanup scripts. This skill makes those steps check-first and recoverable.

The `agent-guard` CLI lives in branch claude/cross-agent-skills, folder cross-agent-skills/. Install with `pip install -e ./cross-agent-skills`. Without the CLI, follow the steps as manual checks.

## Before a risky task
1. In a git repo: `agent-guard snapshot --label <short-task-name>`. It saves tracked changes and untracked files under `.git/agent-guard/`.
2. In any folder, git or not: `agent-guard backup` copies every file (skips .git, node_modules, build and similar).
3. Note the name it prints.

## Before a script that may delete files
Run it through `agent-guard run -- <command>`. It backs up the folder first, then runs the command. If the script deletes the wrong thing, `agent-guard restore` brings the files back.

## Before any discard-type command
1. Run `agent-guard check -- <the exact command>`.
2. Exit 0: go ahead.
3. Exit 2: stop and ask the user. Do not work around it, for example by splitting the command or using another tool.
4. If the user approves one rule, they run it themselves: `AGENT_GUARD_ALLOW=<rule-id> <command>`.

## If work was lost
1. `agent-guard list` shows snapshots and backups, newest last.
2. `agent-guard restore` restores the newest one. Pass a name to pick another. Existing files are kept unless you pass `--force`.

## Claude Code hook (automatic)
Add the PreToolUse hook from docs/INSTALL.md. Commands that can delete (rm, find, shred, python, node, bash) trigger a folder backup first, at most once every two minutes. Blocked commands get a snapshot.
