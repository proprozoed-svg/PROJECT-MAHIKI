# cross-agent-skills

Two small tools, each with a portable skill, for real problems people hit with AI coding agents (Claude Code, Codex CLI, Cursor, Gemini CLI, Copilot).

| Tool | Fixes | Skill |
|---|---|---|
| `agent-guard` | Agents discarding uncommitted work with `git restore`, `git reset --hard`, `git clean`, `rm -rf`, `find -delete` | `skills/agent-guard/` |
| `agent-rules` | Rules silently ignored: wrong file name (`Agent.md`), stale copies per agent, rules pointing at paths that no longer exist | `skills/agent-rules/` |

## Why these two
Complaints checked (see the project page for links): deleted files and lost work after git and shell commands, and rules files that agents read inconsistently or not at all.

## Quick start
```
pip install -e .
agent-guard snapshot --label before-refactor
agent-guard check -- git reset --hard       # exit 2 = blocked
agent-guard restore                          # newest snapshot back

agent-rules init                             # AGENTS.md + copies
agent-rules sync                             # after editing AGENTS.md
agent-rules doctor                           # what agents will miss
```

Per-agent setup (Claude Code hook, Codex, Cursor, Gemini CLI, Copilot): [docs/INSTALL.md](docs/INSTALL.md).

## Limits (not done)
- `agent-guard` matches command text. It does not stop an agent that writes a script which deletes files. Snapshots are the backstop there.
- Only git repositories are snapshotted. Non-git folders get no snapshot.
- The Claude Code hook is the only automatic guard. Other agents need the skill instructions or their own setting.
- Not published to PyPI. That needs the owner's PyPI account.
- No Windows testing yet; tests were run on Linux only.

## Tests
```
python -m unittest discover -s tests
```

## License
MIT. See [LICENSE](LICENSE).
