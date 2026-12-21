---
name: agent-rules
description: Use when a project has or needs agent rules (AGENTS.md, CLAUDE.md, GEMINI.md, Copilot or Cursor rules), to keep the per-agent copies in sync and check that agents will actually read them.
---

# agent-rules

Agents silently skip rules when the file has the wrong name (`Agent.md` instead of `AGENTS.md`), when copies drift apart, or when a rule points at a path that no longer exists. This skill keeps one source file and checks it.

## Steps
1. If there is no `AGENTS.md`, run `agent-rules init`. It creates a template and the copies.
2. Edit only `AGENTS.md`. Never edit the generated files, they say so in their header.
3. Run `agent-rules sync` after each edit.
4. Run `agent-rules doctor` before you finish. Fix every ERROR. Read each WARN and decide.
5. In CI, run `agent-rules sync --check` so a stale copy fails the build.

## Rules of thumb
- Keep `AGENTS.md` short. Put long detail in linked docs, because some agents cut long rule files off.
- Put setup commands (install, test) in the rules. Put installs that need network in the environment setup script, since many agent sandboxes lose network after setup.
