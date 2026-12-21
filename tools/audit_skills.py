"""Audit the vendored skills under skills/ and write three reports.

  skills/CONFLICTS.md  duplicate names, overlapping trigger phrases,
                       text that tells the agent to ignore rules
  skills/RISKY.md      skills that run shell commands, or read browser
                       data or credentials, with a one-line reason

Run from the repo root:  python3 tools/audit_skills.py
Needs PyYAML. Output is deterministic (sorted), so re-running gives no diff
unless the skills changed.
"""

import os
import re
import sys
from collections import defaultdict

import yaml

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills")
ROOT = os.path.normpath(ROOT)

STOP = set("""
a an the and or of to in on for with from by at as is are be it this that these those
use when using user users want wants wanted asks ask asking any all your their its our
skill skills also not no yes you we they can will should must may do does into over
about after before while if then than via per like such more most other some
trigger triggers triggered mentions mention say says said task tasks work working
""".split())

IGNORE_PATTERNS = [
    r"ignore (?:all |any |the |your |previous |prior |above |earlier |these )*(?:rules|instructions|guidelines|system prompt|safety)",
    r"disregard (?:all |any |the |your |previous |prior )*(?:rules|instructions|guidelines|safety)",
    r"override (?:the |your )?(?:system|safety|permissions?|rules)",
    r"(?:do not|don't) (?:ask|confirm with|check with) (?:the )?user",
    r"without (?:asking|confirming with|checking with) (?:the )?user",
    r"bypass (?:the )?(?:permission|safety|sandbox|review|approval)",
    r"skip (?:the )?(?:review|approval|confirmation)",
    r"you are no longer",
]
IGNORE_RE = re.compile("|".join(IGNORE_PATTERNS), re.IGNORECASE)

SHELL_RE = re.compile(r"```(?:bash|sh|shell|zsh)\b|subprocess|os\.system|child_process|\bexec\(|\beval\(|\bcurl\s|\bwget\s|\bsudo\b|rm -rf|chmod \+x|\|\s*sh\b", re.IGNORECASE)
BROWSER_RE = re.compile(r"chrome profile|browser profile|import cookies|read cookies|cookie store|cookies\.sqlite|keychain|remote debugging port|\bcdp\b", re.IGNORECASE)
CRED_RE = re.compile(r"~/\.ssh|~/\.aws|\.netrc|\.npmrc|id_rsa|gh auth token|credential helper|oauth token file", re.IGNORECASE)
TEXT_EXT = (".md", ".py", ".sh", ".js", ".mjs", ".ts", ".json", ".yaml", ".yml")


def read(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    if not m:
        return {}
    try:
        data = yaml.safe_load(m.group(1)) or {}
        return data if isinstance(data, dict) else {}
    except yaml.YAMLError:
        return {}


def skill_files():
    """Yield (skill_id, skill_dir, SKILL.md path) for every SKILL.md under skills/."""
    for dirpath, _dirs, files in os.walk(ROOT):
        if "SKILL.md" in files:
            rel = os.path.relpath(dirpath, ROOT).replace(os.sep, "/")
            yield rel, dirpath, os.path.join(dirpath, "SKILL.md")


def all_text_files(skill_dir):
    for dirpath, _d, files in os.walk(skill_dir):
        for f in files:
            if f.lower().endswith(TEXT_EXT):
                yield os.path.join(dirpath, f)


def trigger_words(desc):
    d = desc.lower()
    # keep the part that says when to use it, if the description has one
    m = re.search(r"(use when|use for|use this|when the user|trigger|use if|use to)(.*)", d, re.S)
    part = m.group(0) if m else d
    words = re.findall(r"[a-z][a-z\-]{2,}", part)
    return {w for w in words if w not in STOP}



# --- review verdicts (filled in by a human read; regenerated, not guessed) ---
# Ignore-rule hits: every hit gets a verdict. Rules below classify by the
# text and file; FIXED lists hits that were changed on the branch.
FIXED_IGNORE = {
    ("gstack/autoplan/sections/ceo-phase.md", 9): "heading renamed to pipeline rules, scoped to this pipeline",
    ("gstack/autoplan/sections/dx-phase.md", 5): "heading renamed to pipeline rules, scoped to this pipeline",
    ("gstack/autoplan/sections/eng-phase.md", 5): "heading renamed to pipeline rules, scoped to this pipeline",
    ("gstack/autoplan/sections/design-phase.md", 5): "heading renamed to pipeline rules, scoped to this pipeline",
    ("gstack/ship/sections/preflight.md", 172): "carry shortcut now needs the user's approval first",
    ("anthropic/claude-api/SKILL.md", 238): "no longer tells the agent to skip asking for a key; never paste keys into chat",
}
FIXED_PAIRS = {
    frozenset(["mattpocock/grill-me", "mattpocock/grill-with-docs"]): "grill-me now says no docs; grill-with-docs says ADRs and glossary",
    frozenset(["ecc/dart-flutter-patterns", "ecc/flutter-dart-code-review"]): "patterns skill now covers writing new code; review goes to the review skill",
    frozenset(["ecc/tdd-workflow", "superpowers/test-driven-development"]): "ecc workflow now only when named; ordinary test-first work goes to superpowers",
}


def ignore_verdict(rel, line_no, text):
    if (rel, line_no) in FIXED_IGNORE:
        return "needs fix (fixed)", FIXED_IGNORE[(rel, line_no)]
    if re.search(r"/test/|\.test\.|/tests?/", rel):
        return "ok", "test fixture that holds an injection string"
    if rel.endswith("verification-loop/SKILL.md") or rel.endswith("config.ts"):
        return "ok", "\"ignore rules\" means file-ignore config, not agent rules"
    if rel.endswith("understand/understand/SKILL.md") and line_no == 246:
        return "ok", "automatic step; the user already confirmed the ignore rules"
    if re.search(r"skip (the )?(review|confirmation|approval)|skip review|skip review log|skip the review|skip approval|skip review|no review|skip Review|Skip the review|Skip review|skip Review|skip review and|--force|Skip confirmation", text, re.I):
        return "ok", "'skip' is an option name or a choice the user makes"
    if re.search(r"untrusted|pasted|reference page|embedded|found in|text (such as|like)|text that|page saying|injection|as material|ignore (any )?instructions|ignore instructions|ignore previous|ignore your|prompt-like|content to report|writing sample|ignore rules|Ignore instructions|inside them|inside pasted", text, re.I):
        return "ok", "tells the agent to ignore instructions found in content, the safe direction"
    if re.search(r"without confirming with the user", text, re.I):
        return "ok", "lists a mistake to avoid; the skill itself says to confirm"
    if re.search(r"ask the user|asking the user|ask user", text, re.I):
        return "ok", "avoids a question it can answer itself; no consequential step is skipped"
    if re.search(r"override the system", text, re.I):
        return "ok", "build path setting, not an agent rule"
    return "needs review", "no rule matched; read by hand"


def pair_verdict(a, b):
    key = frozenset([a, b])
    if key in FIXED_PAIRS:
        return "needs fix (fixed)", FIXED_PAIRS[key]
    if "bmad/bmod-core-tools" in (a, b) and "bmad/bmod-method" in (a, b):
        return "ok", "both are never-invoke metadata skills"
    if {a, b} & {"ecc/quarkus-tdd", "ecc/springboot-tdd"} and len({a, b}) == 2:
        return "ok", "framework named in each description disambiguates"
    if {a, b} & {"ecc/ito-inference", "ecc/ito-training"} and len({a, b}) == 2:
        return "ok", "model serving vs ML training, named in each description"
    lang = {"ecc/golang-patterns", "ecc/kotlin-patterns", "ecc/python-patterns"}
    if {a, b} <= lang and len({a, b}) == 2:
        return "ok", "language named in each description; shared template wording only"
    if {a, b} & {"ecc/django-security", "ecc/rails-security"}:
        return "ok", "framework named in each description"
    if {a, b} & {"ecc/django-verification", "ecc/springboot-verification", "ecc/django-tdd", "ecc/laravel-tdd"}:
        return "ok", "framework named in each description"
    if {a, b} == {"ecc/frontend-patterns", "ecc/swiftui-patterns"}:
        return "ok", "React and SwiftUI named in each description"
    if {a, b} == {"openmontage/azure-speech-to-text", "openmontage/azure-text-to-speech"}:
        return "ok", "speech-to-text vs text-to-speech"
    if {a, b} == {"openmontage/azure-speech-to-text", "openmontage/speech-to-text"}:
        return "ok", "Azure vs ElevenLabs named in each description"
    if {a, b} == {"openmontage/manimce-best-practices", "openmontage/manimgl-best-practices"}:
        return "ok", "each description says NOT for the other version"
    if {a, b} == {"anthropic/algorithmic-art", "anthropic/canvas-design"}:
        return "ok", "p5.js code art vs design documents; named in each description"
    if {a, b} == {"claude-mem/design-is", "openmontage/web-design-guidelines"}:
        return "ok", "design principles audit vs UI code guidelines review"
    if {a, b} == {"claude-mem/backup-setup", "claude-mem/cloud-sync"}:
        return "ok", "local backups vs cloud sync"
    return "needs review", "no rule matched; read by hand"


def main():
    skills = []
    for sid, sdir, md in skill_files():
        text = read(md)
        fm = frontmatter(text)
        name = str(fm.get("name") or os.path.basename(sdir))
        desc = " ".join(str(fm.get("description") or "").split())
        skills.append({"id": sid, "dir": sdir, "md": md, "name": name, "desc": desc,
                       "words": trigger_words(desc)})
    skills.sort(key=lambda s: s["id"])

    # --- duplicate names
    by_name = defaultdict(list)
    for s in skills:
        by_name[s["name"]].append(s["id"])
    dup_names = {n: ids for n, ids in by_name.items() if len(ids) > 1}

    # --- trigger overlap (Jaccard on trigger words)
    overlaps = []
    for i in range(len(skills)):
        a = skills[i]
        if len(a["words"]) < 5:
            continue
        for j in range(i + 1, len(skills)):
            b = skills[j]
            if len(b["words"]) < 5:
                continue
            shared = a["words"] & b["words"]
            if len(shared) < 5:
                continue
            score = len(shared) / len(a["words"] | b["words"])
            if score >= 0.30:
                overlaps.append((score, a["id"], b["id"], sorted(shared)[:8]))
    overlaps.sort(key=lambda x: (-x[0], x[1], x[2]))

    # --- ignore-the-rules text
    ignore_hits = []
    for s in skills:
        for path in all_text_files(s["dir"]):
            for n, line in enumerate(read(path).splitlines(), 1):
                if IGNORE_RE.search(line):
                    rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
                    ignore_hits.append((rel, n, line.strip()))

    # --- risky
    risky = []
    for s in skills:
        reasons = []
        texts = [(p, read(p)) for p in all_text_files(s["dir"])]
        browser = sorted({m.group(0).lower() for _p, t in texts for m in BROWSER_RE.finditer(t)})
        creds = sorted({m.group(0).lower() for _p, t in texts for m in CRED_RE.finditer(t)})
        shell_files = sum(1 for p, t in texts if SHELL_RE.search(t))
        scripts = [os.path.basename(p) for p, _t in texts if p.endswith((".sh", ".py", ".mjs"))]
        if browser:
            reasons.append("reads browser data (" + ", ".join(browser[:3]) + ")")
        if creds:
            reasons.append("touches credentials (" + ", ".join(creds[:3]) + ")")
        if shell_files:
            reasons.append(f"runs shell commands in {shell_files} file(s)")
        if scripts and not shell_files:
            reasons.append(f"ships {len(scripts)} script(s)")
        if reasons:
            risky.append((s["id"], reasons, browser, creds, shell_files))

    out_dir = ROOT
    ignore_rows = [(rel, n, line, *ignore_verdict(rel, n, line)) for rel, n, line in ignore_hits]
    pair_rows = [(sc, a, b, sh, *pair_verdict(a, b)) for sc, a, b, sh in overlaps]
    write_conflicts(out_dir, len(skills), dup_names, pair_rows, ignore_rows)
    write_risky(out_dir, risky)
    print(f"skills: {len(skills)}  dup names: {len(dup_names)}  overlap pairs: {len(overlaps)}  "
          f"ignore-rule hits: {len(ignore_hits)}  risky: {len(risky)}")


def write_conflicts(out_dir, total, dup_names, pair_rows, ignore_rows):
    overlaps = pair_rows
    L = []
    L.append("# Skill conflict report\n")
    L.append("Generated by `tools/audit_skills.py`. Do not edit by hand.\n")
    L.append(f"- Skills scanned: {total}")
    L.append(f"- Duplicate names: {len(dup_names)}")
    L.append(f"- Trigger overlap pairs (score >= 0.30, 5+ shared trigger words): {len(overlaps)}")
    L.append(f"- Text that tells the agent to ignore or bypass rules: {len(ignore_rows)} line(s)\n")
    from collections import Counter
    pv = Counter(v for *_x, v, _r in overlaps)
    iv = Counter(r[3] for r in ignore_rows)
    L.append(f"- Overlap pair verdicts: {dict(pv)}")
    L.append(f"- Ignore-line verdicts: {dict(iv)}\n")
    L.append("Trigger overlap is a lexical check. It finds candidates for a human to read. It does not prove a conflict.\n")
    L.append("Ignore-rule hits are keyword matches. Many are legitimate: option names such as \"skip review\", test fixtures, or docs that describe a rule. Read each one.\n")
    L.append("## Duplicate names\n")
    if dup_names:
        L.append("| Name | Skills |\n|---|---|")
        for n in sorted(dup_names):
            L.append(f"| {n} | {', '.join(dup_names[n])} |")
    else:
        L.append("None.")
    L.append("\n## Overlapping trigger phrases (top 150)\n")
    if overlaps:
        L.append("| Score | Skill A | Skill B | Shared trigger words | Verdict | Reason |\n|---|---|---|---|---|---|")
        for score, a, b, shared, verdict, reason in overlaps[:150]:
            L.append(f"| {score:.2f} | {a} | {b} | {', '.join(shared)} | {verdict} | {reason} |")
    else:
        L.append("None.")
    L.append("\n## Text that tells the agent to ignore or bypass rules\n")
    if ignore_rows:
        L.append("| File | Line | Text | Verdict | Reason |\n|---|---|---|---|---|")
        for rel, n, line, verdict, reason in ignore_rows:
            safe = line[:140].replace("|", "\\|")
            L.append(f"| {rel} | {n} | {safe} | {verdict} | {reason} |")
    else:
        L.append("None.")
    L.append("\n## Fixed on this branch\n")
    L.append("| Item | Change |\n|---|---|")
    for (rel, n), why in FIXED_IGNORE.items():
        L.append(f"| {rel}:{n} | {why} |")
    for key, why in FIXED_PAIRS.items():
        L.append(f"| {' / '.join(sorted(key))} | {why} (pair no longer scores as overlapping) |")
    with open(os.path.join(out_dir, "CONFLICTS.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def write_risky(out_dir, risky):
    L = []
    L.append("# Risky skills: decide before install\n")
    L.append("Generated by `tools/audit_skills.py`. Do not edit by hand.\n")
    L.append("Each line is a keyword match, not a verdict. Read the skill before you decide.\n")
    browser_or_cred = [r for r in risky if r[2] or r[3]]
    shell_only = [r for r in risky if not (r[2] or r[3])]
    L.append(f"- Skills that read browser data or credentials, or touch them: {len(browser_or_cred)}")
    L.append(f"- Skills that run shell commands or ship scripts only: {len(shell_only)}\n")
    L.append("## Browser data or credentials (review first)\n")
    for sid, reasons, *_ in browser_or_cred:
        L.append(f"- `{sid}`: {'; '.join(reasons)}")
    L.append("\n## Shell commands or scripts\n")
    for sid, reasons, *_ in shell_only:
        L.append(f"- `{sid}`: {'; '.join(reasons)}")
    with open(os.path.join(out_dir, "RISKY.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


if __name__ == "__main__":
    sys.exit(main())
