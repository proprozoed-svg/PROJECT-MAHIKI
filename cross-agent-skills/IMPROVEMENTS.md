# Improvements: cross-agent-skills

Ranked by value and risk. Researched 2026-12-21 (web search; Agent-Reach was not installed, so no Agent-Reach sources).

## Done in this pass
1. **Fixed: `git -C <dir> reset --hard` was allowed.** Git global options (`-C`, `-c`, `--git-dir=`, `--no-pager`) sat between `git` and the subcommand, so every git rule missed them. All six git rules now share a `GIT` prefix that skips those options. Test: `tests/test_guard_git_options.py` (26 tests pass).

## Next, ranked
2. **Rules are text matches, not a guard on what runs.** Research shows the same gap in peer tools (e.g. `destructive_command_guard`, `cc-safety-net`): wrapped scripts and `python -c` can still delete. Low-risk add: a `--dry-run` that prints the verdict without running, so users can test rules. Not done.
3. **Skill trigger accuracy.** agentskills.io publishes a method to test and tune `description` so the skill loads on the right prompts. Our descriptions were written by hand and never measured. Next: 10 should-trigger and 10 should-not-trigger prompts per skill. Not done.
4. **Compare with existing tools.** `dcg` and `cc-safety-net` already ship Claude Code hooks. Our README should say how agent-guard differs (backup-first, restore, cross-agent rules). Docs-only, low risk. Not done.
5. **PyPI release.** Needs the owner's PyPI account and trusted publisher (see RELEASE.md). Owner step, not done.

## Sources
- agentskills.io, optimizing descriptions: https://agentskills.io/skill-creation/optimizing-descriptions
- destructive_command_guard: https://github.com/Dicklesworthstone/destructive_command_guard
