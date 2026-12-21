"""Score routing prompts against skill descriptions with TF-IDF cosine similarity.

Input:  skills/routing_cases.json  [{"prompt": "...", "expected": "pack/name"}, ...]
Skills: every SKILL.md under skills/ (folder id and frontmatter description)

For each prompt it prints the top 3 skills. It flags:
  CLOSE  the top two scores are within 10 percent of each other
  MISS   the expected skill is not in the top 3
  (expected "none" means no vendored skill should match: a top score of 0.2 or more is a MISS)

Run from the repo root:  python3 tools/check_routing.py [--verbose] [routing_heldout.json]
"""

import json
import math
import os
import re
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.normpath(os.path.join(HERE, "..", "skills"))
STOP = set("""
a an the and or of to in on for with from by at as is are be it this that these those
use when using user users want wants asks ask any all your their its our you we they
can will should must may do does into over about after before while if then than via
i me my please just get make like can could would also not no yes some more most
""".split())


def tokens(text):
    out = []
    for w in re.findall(r"[a-z][a-z0-9\-]*", text.lower()):
        if w in STOP or len(w) < 2:
            continue
        out.append(w)
        if "-" in w:  # also index the parts: "pytest" and "python-testing" both help
            out.extend(p for p in w.split("-") if len(p) >= 3 and p not in STOP)
    return out


def load_skills():
    skills = {}
    for dirpath, _d, files in os.walk(SKILLS):
        if dirpath == SKILLS:  # quarantined skills are not part of the tree
            _d[:] = [d for d in _d if d != "_quarantine"]
        if "SKILL.md" not in files:
            continue
        rel = os.path.relpath(dirpath, SKILLS).replace(os.sep, "/")
        text = open(os.path.join(dirpath, "SKILL.md"), encoding="utf-8", errors="ignore").read()
        m = re.match(r"^---\n(.*?)\n---", text, re.S)
        desc = ""
        name = os.path.basename(dirpath)
        if m:
            try:
                fm = yaml.safe_load(m.group(1)) or {}
                desc = " ".join(str(fm.get("description") or "").split())
                name = str(fm.get("name") or name)
            except yaml.YAMLError:
                pass
        skills[rel] = {"name": name, "desc": desc}
    return skills


def main():
    verbose = "--verbose" in sys.argv
    case_file = "routing_cases.json"
    for arg in sys.argv[1:]:
        if arg.endswith(".json"):
            case_file = arg
    cases = json.load(open(os.path.join(SKILLS, case_file), encoding="utf-8"))
    skills = load_skills()
    ids = sorted(skills)
    docs = {i: tokens(skills[i]["desc"] + " " + skills[i]["name"]) for i in ids}
    df = {}
    for toks in docs.values():
        for t in set(toks):
            df[t] = df.get(t, 0) + 1
    n = len(ids)

    def vec(toks):
        tf = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        v = {t: (1 + math.log(c)) * math.log((n + 1) / (df.get(t, 0) + 1)) for t, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    dvec = {i: vec(docs[i]) for i in ids}
    close, miss, rows = 0, 0, []
    for case in cases:
        q = vec(tokens(case["prompt"]))
        scored = []
        for i in ids:
            s = sum(q[t] * dvec[i].get(t, 0.0) for t in q)
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        top = scored[:3]
        exp = case["expected"]
        flags = []
        if len(scored) >= 2 and scored[1][0] >= 0.9 * scored[0][0]:
            flags.append("CLOSE")
            close += 1
        in_top = exp in [i for _s, i in top]
        if exp == "none":
            # no vendored skill should claim this prompt: only a clear match is a miss
            if top and top[0][0] >= 0.2:
                flags.append("MISS")
        elif not in_top:
            flags.append("MISS")
        if "MISS" in flags:
            miss += 1
        rows.append((case["prompt"], exp, top, flags))
        if flags or verbose:
            print(f"{' '.join(flags) or 'ok':12} {case['prompt'][:70]}")
            print(f"             expected: {exp}")
            for s, i in top:
                print(f"             {s:.3f}  {i}")
    print(f"prompts: {len(cases)}  close: {close}  miss: {miss}  pass: {len(cases) - sum(1 for r in rows if r[3])}")
    # A miss is a routing failure: exit non-zero so a red result cannot pass unnoticed.
    return 1 if miss else 0


if __name__ == "__main__":
    sys.exit(main())
