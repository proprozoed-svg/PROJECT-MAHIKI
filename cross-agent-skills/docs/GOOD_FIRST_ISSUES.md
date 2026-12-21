# Good first issues (ideas, not yet filed)

Each one is small, has a clear test, and is labelled `good first issue`. File these as GitHub issues when you want outside help. Nothing has been filed yet.

1. **`agent-rules doctor`: check that AGENTS.md is not longer than the target agent's cap.** Add a per-agent limit table in `agent_rules/cli.py` and a warning per agent. Test with a 40 KB file.
2. **`agent-guard check`: add a rule for `git branch -D`.** Deleting a branch with unmerged commits loses work. Test that `git branch -d` stays allowed.
3. **`agent-guard list --json`.** Print snapshots as JSON (name, kind, created, files saved) for scripts. Test the output shape.
4. **`agent-handoff show --max-lines N`.** Truncate long notes for small context windows. Test that the "Next step" section is always kept.
5. **Windows path test.** Add a test that `agent-rules doctor` flags a backticked path with backslashes, e.g. `src\\app.py`, and suggests the forward-slash form.
6. **Skill for Gemini CLI hooks.** When Gemini CLI supports hooks in your version, add a `docs/INSTALL.md` section. Docs-only; check the current Gemini CLI docs first.
7. **`agent-guard backup --dry-run`.** Print which files would be copied and the total size, without copying. Test the size cap message.
