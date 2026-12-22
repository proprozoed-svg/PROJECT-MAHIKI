# Changelog

All notable changes to this project are listed here. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [SemVer](https://semver.org/).

## [Unreleased]

### Fixed
- The hook let a destructive command run when saving a snapshot or backup crashed (non-UTF-8 changes, or a link pointing outside the folder).
- More ways to discard work are now caught: `rm` with flags in any order, `git switch -f`, `git branch -D`, `git push origin +branch`, `git restore --staged --worktree`, `git checkout HEAD -- file`.

### Known limit
- `git checkout <file>` without `--` is not caught, because it looks the same as switching to a branch.

## [0.1.0] - 2026-12-21

### Added
- `agent-guard`: `check` classifies shell commands and exits 2 on discard-type commands (git reset --hard, restore, clean, stash drop, force push, rm -r, find -delete, shred).
- `agent-guard snapshot` and `restore`: save and restore uncommitted git work under `.git/agent-guard/`.
- `agent-guard backup` and `run`: full-folder file backups that work without git; `run` backs up before a command.
- `agent-guard hook`: Claude Code PreToolUse hook.
- `agent-rules init`, `sync` (with `--check` for CI) and `doctor`: one AGENTS.md copied to CLAUDE.md, GEMINI.md, Copilot and Cursor rule files; doctor flags wrong names, stale copies, oversized files and missing paths.
- `agent-handoff save` and `show`, plus Claude Code `hook pre-compact` and `hook session-start`.
- Skills: `skills/agent-guard`, `skills/agent-rules`, `skills/agent-handoff` (SKILL.md).
- 24 unit tests; CI on Ubuntu, macOS and Windows for Python 3.10 and 3.13.

### Known limits
- Command checks match text; script deletes are covered by backup, not the check.
- Compaction hook output format depends on the Claude Code version.
- Automatic hooks exist for Claude Code only.
