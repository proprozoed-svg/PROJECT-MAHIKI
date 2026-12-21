# cross-agent-skills

Two small tools, each with a portable skill, for real problems people hit with AI coding agents (Claude Code, Codex CLI, Cursor, Gemini CLI, Copilot).

| Tool | Fixes | Skill |
|---|---|---|
| `agent-guard` | Agents discarding uncommitted work with `git restore`, `git reset --hard`, `git clean`, `rm -rf`, `find -delete` | `skills/agent-guard/` |
| `agent-rules` | Rules silently ignored: wrong file name (`Agent.md`), stale copies per agent, rules pointing at paths that no longer exist | `skills/agent-rules/` |
| `agent-handoff` | Lost goal and decisions after context compaction | `skills/agent-handoff/` |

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

agent-guard backup                           # copy whole folder, no git needed
agent-guard run -- python3 cleanup.py        # back up first, then run
agent-handoff save --goal "..." --next "..." # note survives compaction
```

Per-agent setup (Claude Code hook, Codex, Cursor, Gemini CLI, Copilot): [docs/INSTALL.md](docs/INSTALL.md).

## Limits (not done)
- `agent-guard` checks command text. A script that deletes files is only covered by `agent-guard run` or the Claude Code hook's backup, not by the check itself.
- Backups copy file content, skipping .git, node_modules and build folders. Each backup is capped at 500 MB, and files over 50 MB are skipped and listed in the metadata.
- Automatic hooks exist for Claude Code only. Other agents rely on the skill instructions.
- Compaction hook output format depends on the Claude Code version.
- Not published to PyPI. That needs the owner's PyPI account.
- CI runs on Ubuntu, macOS and Windows (Python 3.10 and 3.13). Check the PR's Actions tab for the real result.

## Tests
```
python -m unittest discover -s tests   # 24 tests, also run in CI on 3 OSes
```

## Releases
Not on PyPI yet. Release steps the owner does (create the PyPI project, add the trusted publisher, push a tag) are in [RELEASE.md](RELEASE.md). Changes: [CHANGELOG.md](CHANGELOG.md). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md). Ideas for first contributions: [docs/GOOD_FIRST_ISSUES.md](docs/GOOD_FIRST_ISSUES.md).

## License
MIT. See [LICENSE](LICENSE).
