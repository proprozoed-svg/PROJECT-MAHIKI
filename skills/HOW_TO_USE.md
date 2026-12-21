# How to use these skills

> **Total footprint:** `skills/` is about 350 MB on disk (taste, pptmaster and archify are the largest). Install only the packs you use; copy SKILL.md and the files it references.

Copy paths only. Nothing here installs a hook, a plugin or a package. Read `RISKY.md` before you copy a skill that runs shell commands or touches credentials.

Each skill is a folder with a `SKILL.md` at its top. Pick a skill in `INDEX.md`, then copy its whole folder, not just the `SKILL.md`, because it links to files next to it.

## Claude Code

- Personal (all projects): copy the folder to `~/.claude/skills/<folder-name>/`.
- One project: copy it to `<your-repo>/.claude/skills/<folder-name>/`.
- Start a new session so the skill list reloads. Ask for it by name or describe the job.

## Claude.ai

- Use the skills section in Settings. Upload one skill folder at a time, zipped so `SKILL.md` sits at the top of the zip.
- Upload screens change. If the option is missing, paste the body of `SKILL.md` into a project's instructions instead.

## Cursor, Codex and other tools

- These tools do not load skill folders by themselves. Put the rules in the file the tool reads: `AGENTS.md` for Codex, `.cursor/rules/` for Cursor.
- Copy the body of `SKILL.md` (below its frontmatter) into that file, and keep the folder next to it so the links still work.

## Check before you rely on a skill

- `python3 tools/check_usable.py`: frontmatter, links and personal paths. Warnings are name-vs-folder differences in upstream packs.
- `python3 tools/audit_skills.py`: duplicate names, overlapping triggers and ignore-the-rules text (`CONFLICTS.md`, `RISKY.md`).
- Some packs are large (ecc, gstack, openmontage). Copy only the ones you need.
