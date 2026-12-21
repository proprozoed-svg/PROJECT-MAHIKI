---
name: agent-handoff
description: Use in long coding sessions to save the goal, decisions, open files and next step before context compaction, and reload them after, so the agent keeps its thread.
---

# agent-handoff

Long sessions get compacted, and the agent often forgets the goal, the decisions it made, and where it stopped. This skill writes a short note to `.agent-handoff/handoff.md` and reads it back.

The `agent-handoff` CLI lives in branch claude/cross-agent-skills, folder cross-agent-skills/. Install with `pip install -e ./cross-agent-skills`.

## During work
- When you make a decision the user will need later, or finish a step, run:
  `agent-handoff save --goal "<goal>" --decision "<decision>" --open <file> --next "<next step>"`
- Keep each line short. The note is read by a fresh agent with no other context.

## After compaction or in a new session
1. Run `agent-handoff show`.
2. Restate the goal and next step to the user in one or two lines, then continue.

## Claude Code (automatic)
Add the hooks from docs/INSTALL.md. The pre-compact hook writes a note from the transcript (first user request, recent files), and the session-start hook prints the note after compaction. A manual goal and decisions are kept when the hook runs again.

## Limits
- The automatic goal is the first user message, which may not be the current goal. Check it and run `save` to fix it.
- Only Claude Code has the hooks. Other agents use `save` and `show` by habit.
