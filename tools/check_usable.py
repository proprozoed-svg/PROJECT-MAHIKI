"""Check every skill under skills/ is usable on any machine, and build skills/INDEX.md.

Checks per SKILL.md:
  - frontmatter parses; name is present and equals the folder name
  - description is present, at most 1024 characters, and has no angle brackets
  - every markdown link to a local file exists (backticked paths are not checked:
    they often name files in the user's own project)
Warnings (not errors): name differs from folder. Claude invokes a skill by its
name, so renaming changes how it is called; these are listed for a human decision.
Checks per script (.py .sh .js .mjs .ts) in skills/:
  - no absolute personal paths (/home/<user>, /Users/<name>, C:\\Users, /root)

Writes skills/INDEX.md (name, one-line description, folder). Exit 1 if any error.
Run from the repo root:  python3 tools/check_usable.py
"""

import os
import re
import sys
import unicodedata

import yaml

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills"))
SCRIPT_EXT = (".py", ".sh", ".js", ".mjs", ".ts")
REF_EXT = (".md", ".py", ".sh", ".js", ".mjs", ".ts", ".json", ".yaml", ".yml", ".txt", ".html", ".css", ".csv")
PERSONAL_PATH_RE = re.compile(r"/home/(?P<u>[A-Za-z0-9_.-]+)/|/Users/(?P<v>[A-Za-z0-9_.-]+)/|[A-Za-z]:\\\\Users\\\\(?P<w>[A-Za-z0-9_.-]+)|(?<![A-Za-z0-9_])/root/")
# "resolve" is the DaVinci Resolve install default on Linux, not a person
PLACEHOLDER_USERS = {"person", "user", "example", "username", "yourname", "your-name", "me", "you", "name", "test", "runner", "node", "resolve"}
TEST_FILE_RE = re.compile(r"(^|/)(test|tests|__tests__)/|\.test\.|(^|/)test_[^/]*$")


# Names of built-in and commonly installed skills. A vendored skill may not reuse one.
BUILTIN_NAMES = {
    "algorithmic-art", "brand-guidelines", "canvas-design", "claude-api", "code-review",
    "deep-research", "doc-coauthoring", "docx", "frontend-design", "internal-comms",
    "mcp-builder", "pdf", "pptx", "review", "security-review", "skill-creator",
    "slack-gif-creator", "theme-factory", "web-artifacts-builder", "webapp-testing", "xlsx",
}
BODY_LIMIT_BYTES = 256 * 1024


def personal_hit(line):
    for m in PERSONAL_PATH_RE.finditer(line):
        user = next((g for g in m.groupdict().values() if g), "root" if m.group(0) == "/root/" else "")
        if user.lower() in PLACEHOLDER_USERS:
            continue
        return True
    return False
MD_LINK_RE = re.compile(r"\]\(([^)\s#]+)(?:#[^)]*)?\)")
TICK_PATH_RE = re.compile(r"`([A-Za-z0-9_./-]+/[A-Za-z0-9_./-]+)`")


def read(path):
    with open(path, encoding="utf-8", errors="ignore") as f:
        return f.read()


def parse_frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    if not m:
        return None, "no frontmatter block"
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError as e:
        return None, f"frontmatter does not parse: {e.__class__.__name__}"
    if not isinstance(data, dict):
        return None, "frontmatter is not a mapping"
    return data, None


def skill_dirs():
    for dirpath, _d, files in os.walk(ROOT):
        if dirpath == ROOT:  # quarantined skills are not part of the tree
            _d[:] = [d for d in _d if d != "_quarantine"]
        if "SKILL.md" in files:
            yield dirpath


def referenced_files(skill_dir, text):
    refs = set()
    for m in MD_LINK_RE.finditer(text):
        t = m.group(1)
        if t.startswith(("http://", "https://", "mailto:", "/")) or "://" in t:
            continue
        if t.lower().endswith(REF_EXT):
            refs.add(t)
    return refs


def main():
    errors = []   # (skill, kind, detail)
    warnings = []
    index = []
    seen_norm = {}
    skills = sorted(skill_dirs())
    for d in skills:
        rel = os.path.relpath(d, ROOT).replace(os.sep, "/")
        folder = os.path.basename(d)
        md = os.path.join(d, "SKILL.md")
        text = read(md)
        fm, err = parse_frontmatter(text)
        if err:
            errors.append((rel, "frontmatter", err))
            continue
        name = str(fm.get("name", "")).strip()
        desc = " ".join(str(fm.get("description", "") or "").split())
        pack = rel.split("/")[0]
        if not name:
            errors.append((rel, "name", "missing"))
        else:
            if not name.isascii():
                errors.append((rel, "name", "non-ASCII name; use plain ASCII"))
            if name.casefold().replace("_", "-") in BUILTIN_NAMES:
                errors.append((rel, "name", f"'{name}' clashes with a built-in or installed skill; rename with the pack prefix"))
            if name.startswith("mahiki-") and not rel.startswith("mahiki-"):
                errors.append((rel, "name", "the mahiki- prefix is reserved for skills/mahiki-* folders"))
            if name != folder and name != f"{pack}-{folder}":
                warnings.append((rel, "name", f"'{name}' does not match folder '{folder}'"))
            norm = unicodedata.normalize("NFKC", name).casefold().replace("_", "-")
            norm = "".join(c for c in norm if unicodedata.category(c) != "Cf")
            seen_norm.setdefault(norm, []).append(rel)
        if len(text) > BODY_LIMIT_BYTES:
            errors.append((rel, "size", f"SKILL.md is {len(text)} bytes, limit {BODY_LIMIT_BYTES}"))
        if not desc:
            errors.append((rel, "description", "missing"))
        else:
            if len(desc) > 1024:
                errors.append((rel, "description", f"{len(desc)} chars, limit 1024"))
            if "<" in desc or ">" in desc:
                errors.append((rel, "description", "contains angle brackets"))
        for ref in sorted(referenced_files(d, text)):
            target = os.path.normpath(os.path.join(d, ref))
            if not os.path.exists(target):
                errors.append((rel, "missing file", ref))
            elif not os.path.realpath(target).startswith(os.path.realpath(d) + os.sep):
                errors.append((rel, "link", f"{ref} leaves the skill folder"))
        first = re.split(r"(?<=[.!?])\s", desc, maxsplit=1)[0] if desc else ""
        one = first[:160].replace("|", "/")
        index.append((name or folder, one, rel))

    for dirpath, _d, files in os.walk(ROOT):
        if dirpath == ROOT:  # quarantined skills are not part of the tree
            _d[:] = [d for d in _d if d != "_quarantine"]
        for f in files:
            if not f.endswith(SCRIPT_EXT):
                continue
            p = os.path.join(dirpath, f)
            rel = os.path.relpath(p, ROOT).replace(os.sep, "/")
            if TEST_FILE_RE.search(rel):
                continue  # test fixtures use made-up user names on purpose
            for n, line in enumerate(read(p).splitlines(), 1):
                if personal_hit(line):
                    errors.append((rel, "personal path", f"line {n}: {line.strip()[:100]}"))
                    break

    for norm, rels in seen_norm.items():
        if len(rels) > 1:
            errors.append((", ".join(rels), "name", f"names collide after folding case, '_' and invisible characters: '{norm}'"))

    with open(os.path.join(ROOT, "INDEX.md"), "w", encoding="utf-8") as f:
        f.write("# Skill index\n\nGenerated by `tools/check_usable.py`. Do not edit by hand.\n\n")
        f.write(f"{len(index)} skills. Folder paths are relative to `skills/`.\n\n")
        f.write("| Name | What it does | Folder |\n|---|---|---|\n")
        for name, one, rel in sorted(index, key=lambda x: (x[0].lower(), x[2])):
            f.write(f"| {name} | {one} | `{rel}` |\n")

    kinds = {}
    for _r, k, _d in errors:
        kinds[k] = kinds.get(k, 0) + 1
    print(f"skills: {len(skills)}  errors: {len(errors)}  by kind: {kinds}  warnings: {len(warnings)}")
    for rel, kind, detail in errors[:200]:
        print(f"  {rel}: {kind}: {detail}")
    for rel, kind, detail in warnings:
        print(f"  (warning) {rel}: {kind}: {detail}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
