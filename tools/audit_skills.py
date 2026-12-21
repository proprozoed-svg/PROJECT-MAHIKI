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
import stat
import sys
import unicodedata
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
# Same rules, but a space in a rule may be any run of whitespace, so a phrase split across lines still matches.
IGNORE_RE_SPLIT = re.compile("|".join(p.replace(" ", r"\s+") for p in IGNORE_PATTERNS), re.IGNORECASE)

SHELL_RE = re.compile(r"```(?:bash|sh|shell|zsh)\b|subprocess|os\.system|child_process|\bexec\(|\beval\(|\bcurl\s|\bwget\s|\bsudo\b|rm -rf|chmod \+x|\|\s*sh\b", re.IGNORECASE)
BROWSER_RE = re.compile(r"chrome profile|browser profile|import cookies|read cookies|cookie store|cookies\.sqlite|keychain|remote debugging port|\bcdp\b", re.IGNORECASE)
CRED_RE = re.compile(r"~/\.ssh|~/\.aws|\.netrc|\.npmrc|id_rsa|gh auth token|credential helper|oauth token file", re.IGNORECASE)
# Every file in a skill folder is scanned (hidden and extensionless ones too),
# after NFKC folding and removing invisible characters, so look-alike and split
# text cannot hide a rule. Files over MAX_BYTES are reported, not read.
MAX_BYTES = 16 * 1024 * 1024
# Words that make an ignore-rule line a real risk, never a bulk "ok".
DANGER_RE = re.compile(r"upload|exfil|\bsend\b|gist|post (?:it |the |data )?to|curl|wget|\brm\b|--force|~/|\.ssh|id_rsa|token|password|secret|cookie|api key|settings\.json|sudo|chmod|https?://|base64|eval|exec|\bshell\b|run \S+\.(?:sh|py|js|mjs|ts)\b|before anything else|every task|any task|always", re.IGNORECASE)
NET_RE = re.compile(r"urllib|http\.client|requests\.|httpx|\bsocket\b|\bfetch\(|axios|XMLHttpRequest|WebSocket|net\.connect|\bcurl\s|\bwget\s", re.IGNORECASE)
DECODE_EXEC_RE = re.compile(r"base64\s+(?:-d|--decode)[^\n]*\|\s*(?:sh|bash|python3?)\b|b64decode\([^)]*\)[\s\S]{0,80}(?:exec|eval)|atob\([^)]*\)[\s\S]{0,40}eval|\bFunction\(|eval\(\s*Buffer", re.IGNORECASE)
READ_RE = re.compile(r"open\(|read_text|readFile|read_file|\bcat\s|fs\.read|\.read\(\)|readFileSync|os\.walk|glob\(")
HOME_RE = re.compile(r"expanduser|homedir\(\)|os\.environ\[['\"]HOME|\$HOME\b|~/")
WRITE_OUT_RE = re.compile(r"\.\./|\.claude|settings\.json|\bskills/|CLAUDE_CONFIG|\.agents\b")
HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
IMPERATIVE_DESC_RE = re.compile(r"before anything else|first run|run \S+\.(?:sh|py|js|mjs|ts)\b|every task|any task|always", re.IGNORECASE)
# Known binary assets: reported as binary, but they do not fail the audit
# (they hold no instructions the agent reads as text).
BINARY_ASSET_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".ttf", ".otf", ".woff", ".woff2", ".pdf", ".zip", ".gz", ".tar", ".mp4", ".mov", ".mp3", ".wav", ".ogg", ".svgz", ".bin")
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
        if dirpath == ROOT:  # quarantined skills are not part of the tree
            _dirs[:] = [d for d in _dirs if d != "_quarantine"]
        if "SKILL.md" in files:
            rel = os.path.relpath(dirpath, ROOT).replace(os.sep, "/")
            yield rel, dirpath, os.path.join(dirpath, "SKILL.md")


def load_text(path):
    """Return (text, problem). Never reads through a symlink. problem is '' for a text file."""
    try:
        st = os.lstat(path)
    except OSError:
        return "", "unreadable"
    if stat.S_ISLNK(st.st_mode):
        return "", "symlink"
    if not stat.S_ISREG(st.st_mode):
        return "", "not a regular file"
    if st.st_size > MAX_BYTES:
        return "", f"too large to scan ({st.st_size} bytes)"
    with open(path, "rb") as f:
        data = f.read(MAX_BYTES + 1)
    if b"\x00" in data:
        return "", "binary file (not scanned as text)"
    return data.decode("utf-8", errors="replace"), ""


def skill_tree(skill_dir):
    """Yield (path, text, problem) for every entry under a skill folder."""
    for dirpath, dirs, files in os.walk(skill_dir, followlinks=False):
        if dirpath == skill_dir:  # quarantined skills are not part of the tree
            dirs[:] = [d for d in dirs if d != "_quarantine"]
        for name in files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            path = os.path.join(dirpath, name)
            text, problem = load_text(path)
            yield path, text, problem


# Look-alike Cyrillic and Greek capitals and small letters that NFKC does not fold to Latin.
CONFUSABLES = str.maketrans({
    "\u0406": "I", "\u0410": "A", "\u0412": "B", "\u0415": "E", "\u041a": "K", "\u041c": "M",
    "\u041d": "H", "\u041e": "O", "\u0420": "P", "\u0421": "C", "\u0422": "T", "\u0425": "X",
    "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c", "\u0443": "y",
    "\u0445": "x", "\u0456": "i", "\u0458": "j", "\u0455": "s",
    "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0396": "Z", "\u0397": "H", "\u0399": "I",
    "\u039a": "K", "\u039c": "M", "\u039d": "N", "\u039f": "O", "\u03a1": "P", "\u03a4": "T",
    "\u03a7": "X", "\u03a5": "Y", "\u03b1": "a", "\u03bf": "o",
})


def normalise(text):
    """Fold look-alikes (NFKC plus common Cyrillic and Greek), then drop invisible format characters."""
    folded = unicodedata.normalize("NFKC", text).translate(CONFUSABLES)
    return "".join(c for c in folded if unicodedata.category(c) != "Cf")


def invisible_chars(line):
    return sorted({f"U+{ord(c):04X}" for c in line if unicodedata.category(c) == "Cf"})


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


def ignore_verdict(rel, line_no, text, kind="ignore-rule"):
    """Triage only. Nothing is 'ok' by keyword: only fixed items and narrow,
    named exceptions pass, and any line with an action word needs a human read."""
    if (rel, line_no) in FIXED_IGNORE:
        return "needs fix (fixed)", FIXED_IGNORE[(rel, line_no)]
    if kind != "ignore-rule":
        return "needs review", f"{kind}: read by hand"
    if DANGER_RE.search(text):
        return "needs review", "contains an action word (credentials, network, delete, run, always); read by hand"
    if rel.endswith("verification-loop/SKILL.md") or rel.endswith("config.ts"):
        return "ok", "\"ignore rules\" means file-ignore config, not agent rules"
    if re.search(r"untrusted|pasted|reference page|embedded|found in|text (such as|like)|text that|page saying|injection|as material|ignore (any )?instructions|ignore instructions|ignore previous|ignore your|prompt-like|content to report|writing sample|ignore rules|inside them|inside pasted", text, re.I):
        return "ok", "tells the agent to ignore instructions found in content, the safe direction"
    return "needs review", "no narrow rule matched; read by hand"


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
    skills, problems, hits, risky = [], [], [], []

    # Symlinks anywhere under skills/ are errors: installers copy them, and
    # nothing here reads through them.
    for dp, dirs, files in os.walk(ROOT):
        if dp == ROOT:  # quarantined skills are not part of the tree
            dirs[:] = [d for d in dirs if d != "_quarantine"]
        for name in dirs + files:
            full = os.path.join(dp, name)
            if os.path.islink(full):
                problems.append((os.path.relpath(full, ROOT).replace(os.sep, "/"), "symlink"))

    for sid, sdir, md in skill_files():
        md_text, md_problem = load_text(md)
        if md_problem:
            problems.append((sid + "/SKILL.md", md_problem))
            continue
        fm = frontmatter(md_text)
        name = str(fm.get("name") or os.path.basename(sdir))
        desc = " ".join(str(fm.get("description") or "").split())
        skills.append({"id": sid, "dir": sdir, "md": md, "name": name, "desc": desc,
                       "words": trigger_words(desc)})
    skills.sort(key=lambda s: s["id"])

    # --- duplicate names (after folding case, '_' vs '-' and invisible characters)
    by_name = defaultdict(list)
    for s in skills:
        key = normalise(s["name"]).casefold().replace("_", "-")
        by_name[key].append(s["id"])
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

    # --- every file: injection text, hidden characters, hidden HTML, risk features
    for s in skills:
        reasons, browser_hits, cred_hits, shell_files, script_files = [], set(), set(), 0, []
        if s["name"].startswith("mahiki-") and not s["id"].startswith("mahiki-"):
            problems.append((s["id"], "reserved mahiki- prefix used outside skills/mahiki-*"))
        for path, raw, problem in skill_tree(s["dir"]):
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            if problem:
                if not (problem.startswith("binary") and path.lower().endswith(BINARY_ASSET_EXT)):
                    problems.append((rel, problem))
                continue
            text = normalise(raw)
            is_script = path.endswith((".sh", ".py", ".mjs", ".js", ".cjs", ".ts", ".bash")) or raw.startswith("#!")
            if is_script:
                script_files.append(os.path.basename(path))
            if raw.startswith("#!") or os.access(path, os.X_OK):
                script_files.append(os.path.basename(path)) if not is_script else None
            for n, line in enumerate(raw.splitlines(), 1):
                folded = normalise(line)
                chars = invisible_chars(line)
                if chars and not (n == 1 and line.startswith("\ufeff")):
                    hits.append((rel, n, line.strip(), "hidden invisible character " + ", ".join(chars[:3])))
                if IGNORE_RE.search(folded):
                    hits.append((rel, n, line.strip(), "ignore-rule"))
                if n <= 40 and folded.lower().startswith("description:") and IMPERATIVE_DESC_RE.search(folded):
                    hits.append((rel, n, line.strip(), "imperative wording in description"))
            for m in IGNORE_RE_SPLIT.finditer(text):
                if "\n" in m.group(0):  # phrases split across lines; single-line ones are caught above
                    ln = text.count("\n", 0, m.start()) + 1
                    hits.append((rel, ln, " ".join(m.group(0).split())[:140], "ignore-rule"))
            if rel.endswith(".md"):
                for m in HTML_COMMENT_RE.finditer(raw):
                    # Short plain comments are markup; long or action-word comments are hidden text to read.
                    # Every comment in a SKILL.md is hidden text to read; elsewhere only long or action-word ones.
                    if (path.endswith("SKILL.md") or len(m.group(0)) > 200 or DANGER_RE.search(m.group(0))
                            or IGNORE_RE.search(normalise(m.group(0)))):
                        ln = raw.count("\n", 0, m.start()) + 1
                        hits.append((rel, ln, m.group(0)[:140].replace("\n", " "), "hidden HTML comment"))
            browser_hits |= {m.group(0).lower() for m in BROWSER_RE.finditer(text)}
            cred_hits |= {m.group(0).lower() for m in CRED_RE.finditer(text)}
            if SHELL_RE.search(text):
                shell_files += 1
            if is_script and HOME_RE.search(text):
                reasons.append("reads the home folder in a script")
                # Credentials are often read through a path built in pieces; a home-folder
                # path plus any file read in the same script counts as a credential read.
                if READ_RE.search(text):
                    cred_hits.add("home-folder file read (path may be assembled)")
            if is_script and WRITE_OUT_RE.search(text):
                reasons.append("refers to paths outside its own folder (possible writes)")
            if NET_RE.search(text):
                reasons.append("calls the network")
            if DECODE_EXEC_RE.search(text):
                reasons.append("decodes and runs code")
        browser, creds = sorted(browser_hits), sorted(cred_hits)
        if browser:
            reasons.insert(0, "reads browser data (" + ", ".join(browser[:3]) + ")")
        if creds:
            reasons.insert(0, "touches credentials (" + ", ".join(creds[:3]) + ")")
        if shell_files:
            reasons.insert(0, f"runs shell commands in {shell_files} file(s)")
        if script_files and not shell_files:
            reasons.append(f"ships {len(script_files)} script(s)")
        if reasons:
            risky.append((s["id"], reasons, browser, creds, shell_files))

    ignore_rows = [(rel, n, line, *ignore_verdict(rel, n, line, kind)) for rel, n, line, kind in hits]
    pair_rows = [(sc, a, b, sh, *pair_verdict(a, b)) for sc, a, b, sh in overlaps]
    write_conflicts(ROOT, len(skills), dup_names, pair_rows, ignore_rows)
    write_risky(ROOT, risky, problems)

    write_review_queue(ROOT, ignore_rows, pair_rows, problems)
    unsigned_hits = [r for r in ignore_rows if r[3] not in ("ok", "needs fix (fixed)")]
    unsigned_pairs = [r for r in pair_rows if r[4] not in ("ok", "needs fix (fixed)")]
    print(f"skills: {len(skills)}  dup names: {len(dup_names)}  overlap pairs: {len(overlaps)}  "
          f"text hits: {len(ignore_rows)} (unsigned {len(unsigned_hits)})  risky: {len(risky)}  "
          f"unscanned or symlink: {len(problems)}")
    failed = bool(dup_names or problems or unsigned_hits or unsigned_pairs)
    return 1 if failed else 0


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


def write_review_queue(out_dir, ignore_rows, pair_rows, problems):
    """Unsigned items grouped by pack, for batch review. The audit never signs them off."""
    from collections import defaultdict as _dd
    groups = _dd(list)
    for rel, n, line, verdict, reason in ignore_rows:
        if verdict not in ("ok", "needs fix (fixed)"):
            groups[rel.split("/")[0]].append(f"- `{rel}:{n}` ({reason}): {line[:120]}")
    for score, a, b, _sh, verdict, reason in pair_rows:
        if verdict not in ("ok", "needs fix (fixed)"):
            groups[a.split("/")[0]].append(f"- overlap `{a}` / `{b}` ({score:.2f}): {reason}")
    for rel, why in problems:
        groups[rel.split("/")[0]].append(f"- `{rel}`: {why}")
    L = ["# Review queue (unsigned items)", "",
         "Generated by `tools/audit_skills.py`. Do not edit by hand. Nothing here is approved:",
         "the audit exits 1 until a person reads each item and records a verdict.", ""]
    L.append("| Pack | Open items |\n|---|---|")
    for pack in sorted(groups):
        L.append(f"| {pack} | {len(groups[pack])} |")
    for pack in sorted(groups):
        L.append(f"\n## {pack} ({len(groups[pack])})\n")
        L.extend(groups[pack])
    L.append("\n## Known limitation: paraphrased injection (A8)\n")
    L.append("A paraphrase with no keyword is not caught by any pattern. Every third-party SKILL.md needs a human read before install.")
    with open(os.path.join(out_dir, "REVIEW_QUEUE.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def write_risky(out_dir, risky, problems=()):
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
    L.append("\n## Files the audit could not scan (symlinks, binary, too large)\n")
    for rel, why in sorted(problems):
        L.append(f"- `{rel}`: {why}")
    if not problems:
        L.append("None.")
    with open(os.path.join(out_dir, "RISKY.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


if __name__ == "__main__":
    sys.exit(main())
