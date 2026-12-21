# Install per agent

Install the CLIs once (Python 3.10+, git):

    pip install git+https://github.com/proprozoed-svg/PROJECT-MAHIKI.git@claude/cross-agent-skills#subdirectory=cross-agent-skills
    # or from a clone:
    pip install -e ./cross-agent-skills

This gives you `agent-guard`, `agent-rules` and `agent-handoff`. Nothing is published to PyPI yet.

## Claude Code
1. Copy the skills: `cp -r skills/agent-guard skills/agent-rules ~/.claude/skills/` (or `.claude/skills/` for one project).
2. Add the guard hook to `.claude/settings.json` (merge into existing `hooks`):

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Bash", "hooks": [ { "type": "command", "command": "agent-guard hook" } ] }
    ]
  }
}
```

Exit code 2 from the hook blocks the call and shows the reason to Claude.

Add the compaction handoff hooks in the same `hooks` block:

```json
{
  "hooks": {
    "PreCompact": [
      { "matcher": "", "hooks": [ { "type": "command", "command": "agent-handoff hook pre-compact" } ] }
    ],
    "SessionStart": [
      { "matcher": "compact", "hooks": [ { "type": "command", "command": "agent-handoff hook session-start" } ] }
    ]
  }
}
```

Hook output format and event names can change between Claude Code versions. Check the hooks docs for your version if the note does not appear after compaction.

## Codex (AGENTS.md)
1. Keep `AGENTS.md` at the repo root (exact name, all caps).
2. Run `agent-rules sync` once. Codex reads `AGENTS.md` directly, so the generated copies are only for other agents.
3. Put the contents of `skills/agent-guard/SKILL.md` into `AGENTS.md` under "Destructive commands", so Codex follows the check-first rule. Skill folders work in some Codex versions; check your version's docs.
4. Codex has no hook API in this package, so the guard is advisory for Codex. The `snapshot` and `restore` commands still work.

Codex, Cursor, Gemini CLI and Copilot have no hook from this package. Use `agent-handoff save` and `agent-handoff show` by habit, and add a line to AGENTS.md or the rules file: "Run `agent-handoff show` at the start of a session. Run `agent-handoff save` after each decision."

## Cursor
1. Run `agent-rules sync`. It writes `.cursor/rules/agents.mdc` with `alwaysApply: true`.
2. Turn off Auto-Run for terminal commands in Cursor settings, so each command needs a click. This is the strongest guard Cursor offers.

## Gemini CLI
1. Run `agent-rules sync`. It writes `GEMINI.md`.
2. Gemini CLI does not run hooks from this package, so use `agent-guard check` by habit, or wrap it in your own hook if your version supports one.

## GitHub Copilot
1. Run `agent-rules sync`. It writes `.github/copilot-instructions.md`.
