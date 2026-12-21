#!/usr/bin/env python3
"""Build docs/features/catalog.html from the feature-card JSON on the research branches.

The cards live under docs/features/*.json on each research branch. This script:

1. fetches each branch from origin (or reads a local folder with --source-dir),
2. reads every docs/features/*.json file it finds there,
3. normalises the cards, because the files use different field names,
4. validates them, merges them into one list and reports what it found,
5. writes ONE self-contained HTML page (no network, no CDN, no external files).

Re-run it any time the branches change:

    python3 tools/build_catalog.py                    # fetch origin, write the page
    python3 tools/build_catalog.py --no-fetch         # use the remote refs already here
    python3 tools/build_catalog.py --source-dir DIR   # read *.json from DIR (offline)

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "features" / "catalog.html"
FEATURES_DIR = "docs/features"

RESEARCH_BRANCHES = [
    "claude/features-voice",
    "claude/features-control",
    "claude/features-memory",
    "claude/features-senses",
    "claude/features-create",
    "claude/features-safety",
]

STATUSES = ("verified", "corrected", "partial", "unverified", "lead", "fiction", "design_idea")
NOT_CONFIRMED = ("lead", "unverified", "design_idea")
EFFORTS = ("S", "M", "L")
REQUIRED = ("id", "name")

# Keys that have a dedicated place on the page. Every other key is shown under "More".
KNOWN_KEYS = {
    "id", "name", "area", "jarvis_version", "what_it_does", "real_world_today",
    "maturity", "local_doable", "hardware", "risks_and_safety", "effort", "sources",
    "verified", "verification", "source_check", "status", "tier", "lead_reason",
    "mahiki_fit", "mahiki_status", "licence_risk", "license", "related", "see_also",
}


# ---------------------------------------------------------------- reading

def git(*args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args],
        capture_output=True, text=True, check=True,
    )
    return result.stdout


def read_branch(branch: str, fetch: bool, warnings: list[str]) -> tuple[str | None, list[tuple[str, bytes]]]:
    """Return (short commit, [(file name, bytes), ...]) for one research branch."""
    ref = f"origin/{branch}"
    if fetch:
        try:
            git("fetch", "--quiet", "origin", branch)
        except subprocess.CalledProcessError as exc:
            warnings.append(f"{branch}: fetch failed, using existing {ref} if present ({exc.stderr.strip()})")
    try:
        sha = git("rev-parse", "--short", ref).strip()
        paths = git("ls-tree", "-r", "--name-only", ref, "--", FEATURES_DIR).splitlines()
    except subprocess.CalledProcessError:
        warnings.append(f"{branch}: no {ref} ref found, branch skipped")
        return None, []
    files = []
    for path in sorted(p for p in paths if p.endswith(".json")):
        blob = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", f"{ref}:{path}"],
            capture_output=True, check=True,
        ).stdout
        files.append((path, blob))
    return sha, files


def read_folder(folder: Path) -> list[tuple[str, bytes]]:
    return [(p.name, p.read_bytes()) for p in sorted(folder.glob("*.json"))]


def extract_cards(payload: Any) -> list[dict] | None:
    """Accept a bare list of cards, or a dict with a 'cards' list. Anything else is None."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("cards"), list):
        return payload["cards"]
    return None


# ---------------------------------------------------------------- normalising

def as_text(value: Any) -> str:
    """Turn any field value into display text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "; ".join(t for t in (as_text(v) for v in value) if t)
    if isinstance(value, dict):
        return "; ".join(f"{k}: {as_text(v)}" for k, v in value.items() if as_text(v))
    return str(value)


def classify_verification(text: str) -> str:
    """Map a free-text verification note to one status. Order matters: the first match wins."""
    v = text.strip().lower()
    if v == "lead":
        return "lead"
    if "design" in v:
        return "design_idea"
    if "fiction" in v:
        return "fiction"
    if "corrected" in v:
        return "corrected"
    if "partial" in v or "partly" in v:
        return "partial"
    if v.startswith("opened") or v == "verified":
        return "verified"
    return "unverified"


def card_status(card: dict) -> tuple[str, str]:
    """Return (status, raw note). Leads win first; then the status-like field the file uses."""
    if card.get("tier") == "lead":
        return "lead", as_text(card.get("lead_reason"))
    status_field = card.get("status")
    if isinstance(status_field, str) and status_field.strip().lower() in STATUSES + ("listed",):
        raw = status_field.strip().lower()
        return ("unverified" if raw == "listed" else raw), ""
    for key in ("source_check", "verification", "verified"):
        if key in card:
            raw = as_text(card[key])
            return classify_verification(raw), raw
    return "unverified", "no verification field on this card"


def as_maturity(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 <= value <= 4:
        return value
    if isinstance(value, str) and value.strip().isdigit() and 0 <= int(value.strip()) <= 4:
        return int(value.strip())
    return None


def local_level(text: str) -> str:
    """yes / partly / no / other, from the first word of local_doable."""
    first = text.strip().split(" ")[0].strip(".,;:").lower() if text.strip() else ""
    if first == "yes":
        return "yes"
    if first in ("partly", "partial", "partially"):
        return "partly"
    if first in ("no", "not"):
        return "no"
    return "other"


def as_sources(value: Any) -> list[dict]:
    out = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict):
            url = as_text(item.get("url"))
            label = as_text(item.get("title") or item.get("label")) or url
        else:
            url = as_text(item)
            label = url
        if not label:
            continue
        # Only plain web links become clickable. Anything else is shown as text.
        safe = url if url.startswith(("https://", "http://")) else ""
        out.append({"label": label, "url": safe})
    return out


def as_fit(value: Any) -> tuple[list[list[str]], str]:
    """Return (rows for display, rating level for filtering)."""
    if isinstance(value, dict):
        rating = as_text(value.get("rating")).lower()
        rows = [[k, as_text(v)] for k, v in value.items() if as_text(v)]
        return rows, rating or "unrated"
    text = as_text(value)
    return ([["note", text]] if text else []), "unrated"


def normalise_card(raw: dict, source: str) -> tuple[dict | None, list[str]]:
    """Return (card, problems). A card with no id or name is dropped and reported."""
    problems = []
    for key in REQUIRED:
        if not as_text(raw.get(key)):
            problems.append(f"{source}: card missing '{key}', dropped")
    if problems:
        return None, problems

    card_id = as_text(raw["id"])
    maturity = as_maturity(raw.get("maturity"))
    if maturity is None:
        problems.append(f"{source}: {card_id} maturity {raw.get('maturity')!r} is not 0-4 (shown as unrated)")

    effort = as_text(raw.get("effort")).upper()
    if effort not in EFFORTS:
        problems.append(f"{source}: {card_id} effort {raw.get('effort')!r} is not S/M/L")
        effort = "?"

    status, status_note = card_status(raw)
    local = as_text(raw.get("local_doable"))
    fit_rows, fit_level = as_fit(raw.get("mahiki_fit"))
    licence = as_text(raw.get("licence_risk")) or as_text(raw.get("license"))

    related = [as_text(x) for x in (raw.get("related") or []) + (raw.get("see_also") or []) if as_text(x)]

    more = {}
    for key, value in raw.items():
        if key not in KNOWN_KEYS and as_text(value):
            more[key] = as_text(value)

    card = {
        "id": card_id,
        "name": as_text(raw["name"]),
        "area": as_text(raw.get("area")) or "uncategorised",
        "jarvis": as_text(raw.get("jarvis_version")),
        "what": as_text(raw.get("what_it_does")),
        "real_world": as_text(raw.get("real_world_today")),
        "hardware": as_text(raw.get("hardware")),
        "risks": as_text(raw.get("risks_and_safety")),
        "local": local,
        "local_level": local_level(local),
        "maturity": maturity,
        "effort": effort,
        "status": status,
        "status_note": status_note,
        "fit": fit_rows,
        "fit_level": fit_level,
        "licence": licence,
        "mahiki_status": as_text(raw.get("mahiki_status")),
        "lead_reason": as_text(raw.get("lead_reason")),
        "related": related,
        "sources": as_sources(raw.get("sources")),
        "more": more,
        "source": source,
    }
    return card, problems


# ---------------------------------------------------------------- merging

def merge_cards(files: list[tuple[str, Any]]) -> tuple[list[dict], dict]:
    """Merge the parsed files into one list. files is [(source label, parsed JSON), ...].

    Returns (cards sorted by area then id, report). The first card seen for an id wins;
    later duplicates are reported, not merged.
    """
    report: dict[str, Any] = {"files": {}, "problems": [], "duplicates": [], "invalid": 0}
    merged: dict[str, dict] = {}
    for source, payload in files:
        cards = extract_cards(payload)
        if cards is None:
            report["problems"].append(f"{source}: not a card list (no 'cards' list), skipped")
            report["files"][source] = 0
            continue
        kept = 0
        for raw in cards:
            if not isinstance(raw, dict):
                report["problems"].append(f"{source}: non-object entry, dropped")
                report["invalid"] += 1
                continue
            card, problems = normalise_card(raw, source)
            report["problems"].extend(problems)
            if card is None:
                report["invalid"] += 1
                continue
            if card["id"] in merged:
                report["duplicates"].append(f"{card['id']} in {source} (kept {merged[card['id']]['source']})")
                continue
            merged[card["id"]] = card
            kept += 1
        report["files"][source] = kept
    cards = sorted(merged.values(), key=lambda c: (c["area"].lower(), c["id"]))
    return cards, report


def summarise(cards: list[dict]) -> dict:
    by_status = {s: 0 for s in STATUSES}
    by_area: dict[str, dict[str, int]] = {}
    for c in cards:
        by_status[c["status"]] = by_status.get(c["status"], 0) + 1
        row = by_area.setdefault(c["area"], {"total": 0, **{s: 0 for s in STATUSES}})
        row["total"] += 1
        row[c["status"]] += 1
    return {
        "total": len(cards),
        "not_confirmed": sum(by_status[s] for s in NOT_CONFIRMED),
        "by_status": by_status,
        "by_area": dict(sorted(by_area.items())),
    }


# ---------------------------------------------------------------- HTML

def json_for_script(data: Any) -> str:
    """JSON that cannot close the <script> tag or break out of it."""
    text = json.dumps(data, ensure_ascii=False)
    return (text.replace("&", "\\u0026").replace("<", "\\u003c")
                .replace(">", "\\u003e").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def render_html(cards: list[dict], meta: dict) -> str:
    payload = {"meta": meta, "cards": cards, "summary": summarise(cards)}
    return HTML_TEMPLATE.replace("/*__DATA__*/null", json_for_script(payload))


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>Mahiki feature catalog</title>
<style>
:root{--bg:#0b0e15;--panel:#151b27;--panel2:#1c2435;--line:#29334a;--text:#e5eaf4;--muted:#9aa6bd;
--blue:#7cb8ff;--purple:#b99cff;--green:#4fd18b;--amber:#f2b84b;--grey:#aab3c5;--teal:#4fc9d1;--slate:#8fa0bd;--red:#ff8a8a}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;-webkit-text-size-adjust:100%}
body{overflow-x:hidden}
.wrap{max-width:1180px;margin:0 auto;padding:16px}
h1,h2,h3,h4{color:var(--blue);line-height:1.25;margin:0}
h1{font-size:1.6rem;margin:4px 0 6px}
h2{font-size:1.15rem;margin:22px 0 10px}
h4{font-size:.82rem;text-transform:uppercase;letter-spacing:.06em;color:var(--blue);margin:14px 0 4px}
p{margin:0}
.sub{color:var(--muted);font-size:.9rem}
.banner{border:1px solid var(--amber);background:#2a2110;color:#ffe2a6;border-radius:12px;padding:12px 14px;margin:14px 0}
.banner strong{color:var(--amber)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px;margin-top:12px}
.stat{background:var(--panel2);border-radius:12px;padding:10px 12px}
.stat b{display:block;font-size:1.5rem;color:var(--text)}
.stat span{color:var(--muted);font-size:.85rem}
.table-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch;margin-top:10px;border-radius:10px;border:1px solid var(--line)}
table{border-collapse:collapse;width:100%;min-width:520px;font-size:.88rem}
th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{color:var(--blue);font-weight:600;background:var(--panel2)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:0}
.filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:16px 0 8px;align-items:end}
.filters .wide{grid-column:1/-1}
label{display:block;font-size:.8rem;color:var(--muted);margin-bottom:4px}
input,select,button{font:inherit;color:var(--text);background:var(--panel2);border:1px solid var(--line);border-radius:10px;min-height:44px;padding:8px 10px;width:100%}
input:focus,select:focus,button:focus,summary:focus{outline:2px solid var(--blue);outline-offset:2px}
button{width:auto;cursor:pointer;padding:8px 14px}
button:hover{border-color:var(--blue)}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin:6px 0 12px}
.count{color:var(--muted);font-size:.9rem}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;min-width:0}
.card[open]{border-color:#3d4f75;background:#171f2e}
.card summary{list-style:none;cursor:pointer;padding:12px 14px;display:block}
.card summary::-webkit-details-marker{display:none}
.card summary::after{content:"Show details";float:right;color:var(--blue);font-size:.78rem;margin-top:3px}
.card[open] summary::after{content:"Hide"}
.top{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px}
.id{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.76rem;color:var(--muted)}
.card h3{font-size:1.02rem;margin:2px 0 6px;color:var(--text)}
.jarvis{color:var(--purple);font-style:italic;font-size:.92rem}
.meta{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;margin-top:8px;font-size:.8rem;color:var(--muted)}
.dots{display:inline-flex;gap:3px;vertical-align:middle}
.dots i{width:9px;height:9px;border-radius:50%;background:var(--line);display:inline-block}
.dots i.on{background:var(--blue)}
.tag{border:1px solid var(--line);border-radius:999px;padding:1px 8px}
.body{padding:0 14px 14px;border-top:1px solid var(--line)}
.body p{margin:2px 0 0}
.body .def{color:var(--purple)}
.fit{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;font-size:.9rem}
.fit b{color:var(--muted);font-weight:500}
.body ul{margin:4px 0 0;padding-left:18px}
.body a{color:var(--blue);overflow-wrap:anywhere}
.more{font-size:.85rem;color:var(--muted)}
.badge{display:inline-block;border-radius:999px;padding:2px 9px;font-size:.74rem;font-weight:600;border:1px solid currentColor;white-space:nowrap}
.s-verified{color:var(--green)}
.s-corrected{color:var(--amber)}
.s-partial{color:var(--teal)}
.s-unverified{color:var(--red)}
.s-lead{color:var(--grey)}
.s-fiction{color:var(--purple)}
.s-design_idea{color:var(--slate)}
.empty{text-align:center;color:var(--muted);padding:30px 10px;display:none}
footer{color:var(--muted);font-size:.8rem;margin:26px 0 10px}
@media (max-width:480px){
 .wrap{padding:12px}
 h1{font-size:1.35rem}
 .card summary::after{display:block;float:none;margin-top:6px}
}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <p class="sub" id="gen"></p>
    <h1>Mahiki feature catalog</h1>
    <p class="sub">Every feature card from the research branches, merged into one page. Tap a card to see its details.</p>
  </header>

  <div class="banner" role="note">
    <strong>Not confirmed.</strong> <span id="banner-text"></span>
  </div>

  <section class="panel" aria-labelledby="sum-h">
    <h2 id="sum-h">Summary</h2>
    <div class="stats" id="stats"></div>
    <div class="table-wrap"><table id="area-table" aria-label="Cards per area by status"></table></div>
    <p class="sub" style="margin-top:10px" id="status-key"></p>
  </section>

  <h2>Find a feature</h2>
  <div class="filters" role="search">
    <div class="wide">
      <label for="q">Search name, id or text</label>
      <input id="q" type="search" placeholder="e.g. wake word, memory, kill switch" autocomplete="off">
    </div>
    <div><label for="f-area">Area</label><select id="f-area"></select></div>
    <div><label for="f-status">Verification status</label><select id="f-status"></select></div>
    <div><label for="f-mat">Maturity (0 fiction to 4 solved)</label><select id="f-mat"></select></div>
    <div><label for="f-local">Runs locally</label><select id="f-local"></select></div>
    <div><label for="f-fit">Mahiki fit</label><select id="f-fit"></select></div>
    <div><label for="f-effort">Effort</label><select id="f-effort"></select></div>
    <div><label for="f-sort">Sort by</label><select id="f-sort"></select></div>
  </div>
  <div class="toolbar">
    <p class="count" id="count" aria-live="polite"></p>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button type="button" id="expand">Open all shown</button>
      <button type="button" id="collapse">Close all</button>
      <button type="button" id="clear">Clear filters</button>
    </div>
  </div>

  <main class="grid" id="cards"></main>
  <p class="empty" id="empty">No card matches these filters. Clear filters or try a shorter search.</p>

  <footer id="foot"></footer>
</div>

<script>
const DATA = /*__DATA__*/null;

const STATUS_LABEL = {verified:"Verified", corrected:"Corrected", partial:"Partly checked",
  unverified:"Unverified", lead:"Lead", fiction:"Fiction", design_idea:"Design idea"};
const STATUS_KEY = {verified:"source opened and checked", corrected:"source opened, claim corrected",
  partial:"source opened, claim only partly checked", unverified:"no checked source",
  lead:"a lead with no source yet", fiction:"fiction from a film or story, not real",
  design_idea:"our own proposal; the closest real pattern is named on the card"};
const LOCAL_LABEL = {yes:"Yes", partly:"Partly", no:"No", other:"Other"};
const NOT_CONFIRMED = ["lead", "unverified", "design_idea"];

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return node;
}
const badge = s => el("span", {class: "badge s-" + s, text: STATUS_LABEL[s] || s});
const dots = n => {
  const wrap = el("span", {class: "dots", role: "img", "aria-label": "maturity " + (n === null ? "unrated" : n + " of 4")});
  for (let i = 0; i < 4; i++) wrap.append(el("i", {class: i < (n || 0) ? "on" : ""}));
  return wrap;
};
const areaOf = c => c.area;
const short = (t, n) => t.length > n ? t.slice(0, n - 1) + "…" : t;

function uniq(list) { return [...new Set(list)]; }

function fillSelect(id, options) {
  const sel = document.getElementById(id);
  sel.replaceChildren(...options.map(([value, label]) => el("option", {value, text: label})));
}

function setup() {
  const {meta, cards, summary} = DATA;
  document.getElementById("gen").textContent =
    "Generated " + meta.generated + " from " + meta.branches.length + " research branches (" +
    meta.branches.map(b => b.branch.replace("claude/", "") + " @ " + (b.sha || "missing")).join(", ") + ")";
  document.getElementById("banner-text").textContent =
    summary.not_confirmed + " of " + summary.total + " cards are lead, unverified or design-idea cards. " +
    "Their facts are not confirmed. Check the sources before you rely on them. " +
    "Partly checked cards are only partly confirmed.";
  document.getElementById("foot").textContent =
    "Built by tools/build_catalog.py. " + meta.problems + " data problem(s) reported at build time" +
    (meta.problems ? ": " + meta.problem_list.slice(0, 5).join(" | ") : "") + ".";

  const stat = (n, label) => el("div", {class: "stat"}, el("b", {text: String(n)}), el("span", {text: label}));
  document.getElementById("stats").replaceChildren(
    stat(summary.total, "cards in total"),
    stat(summary.not_confirmed, "not confirmed"),
    stat(Object.keys(summary.by_area).length, "areas"),
    stat(summary.by_status.verified || 0, "verified"),
  );

  const head = el("tr", {}, el("th", {text: "Area"}), el("th", {class: "num", text: "Cards"}),
    ...STATUSES().map(s => el("th", {class: "num", text: STATUS_LABEL[s]})));
  const rows = Object.entries(summary.by_area).map(([area, row]) =>
    el("tr", {}, el("td", {text: area}), el("td", {class: "num", text: String(row.total)}),
      ...STATUSES().map(s => el("td", {class: "num", text: String(row[s] || 0)}))));
  const totals = el("tr", {}, el("td", {text: "All areas"}), el("td", {class: "num", text: String(summary.total)}),
    ...STATUSES().map(s => el("td", {class: "num", text: String(summary.by_status[s] || 0)})));
  document.getElementById("area-table").replaceChildren(
    el("thead", {}, head), el("tbody", {}, ...rows, totals));
  document.getElementById("status-key").textContent = "Status key: " +
    STATUSES().map(s => STATUS_LABEL[s] + " = " + STATUS_KEY[s]).join("; ") + ".";

  fillSelect("f-area", [["", "All areas"], ...uniq(cards.map(areaOf)).sort().map(a => [a, a])]);
  fillSelect("f-status", [["", "Any status"], ...STATUSES().map(s => [s, STATUS_LABEL[s]])]);
  fillSelect("f-mat", [["", "Any maturity"], ...[0, 1, 2, 3, 4].map(n => [String(n), n + " of 4"])]);
  fillSelect("f-local", [["", "Any"], ...Object.entries(LOCAL_LABEL).map(([k, v]) => [k, v])]);
  fillSelect("f-fit", [["", "Any fit"], ["high", "High"], ["medium", "Medium"], ["low", "Low"], ["unrated", "Unrated"]]);
  fillSelect("f-effort", [["", "Any effort"], ["S", "S (small)"], ["M", "M (medium)"], ["L", "L (large)"]]);
  fillSelect("f-sort", [["maturity-desc", "Maturity, high first"], ["maturity-asc", "Maturity, low first"],
    ["name", "Name, A to Z"], ["effort", "Effort, small first"], ["area", "Area, then id"]]);

  for (const id of ["q", "f-area", "f-status", "f-mat", "f-local", "f-fit", "f-effort", "f-sort"]) {
    document.getElementById(id).addEventListener(id === "q" ? "input" : "change", render);
  }
  document.getElementById("clear").addEventListener("click", () => {
    for (const id of ["q", "f-area", "f-status", "f-mat", "f-local", "f-fit", "f-effort"])
      document.getElementById(id).value = "";
    document.getElementById("f-sort").value = "maturity-desc";
    render();
  });
  document.getElementById("expand").addEventListener("click", () =>
    document.querySelectorAll("#cards details").forEach(d => d.open = true));
  document.getElementById("collapse").addEventListener("click", () =>
    document.querySelectorAll("#cards details").forEach(d => d.open = false));
  render();
}

function STATUSES() { return ["verified", "corrected", "partial", "unverified", "lead", "fiction", "design_idea"]; }

function matches(c, q, f) {
  if (f.area && c.area !== f.area) return false;
  if (f.status && c.status !== f.status) return false;
  if (f.mat !== "" && String(c.maturity) !== f.mat) return false;
  if (f.local && c.local_level !== f.local) return false;
  if (f.fit && c.fit_level !== f.fit) return false;
  if (f.effort && c.effort !== f.effort) return false;
  if (!q) return true;
  const hay = [c.id, c.name, c.area, c.jarvis, c.what, c.real_world, c.hardware, c.risks, c.local,
    c.mahiki_status, c.lead_reason, c.status_note, c.licence, ...c.fit.map(r => r.join(" "))]
    .join(" ").toLowerCase();
  return q.split(/\s+/).every(word => hay.includes(word));
}

function sorter(mode) {
  const rank = {verified:0, corrected:1, partial:2, unverified:3, lead:4, fiction:5, design_idea:6};
  return {
    "maturity-desc": (a, b) => (b.maturity ?? -1) - (a.maturity ?? -1) || a.id.localeCompare(b.id),
    "maturity-asc": (a, b) => (a.maturity ?? 9) - (b.maturity ?? 9) || a.id.localeCompare(b.id),
    "name": (a, b) => a.name.localeCompare(b.name),
    "effort": (a, b) => "SML?".indexOf(a.effort) - "SML?".indexOf(b.effort) || rank[a.status] - rank[b.status],
    "area": (a, b) => a.area.localeCompare(b.area) || a.id.localeCompare(b.id),
  }[mode];
}

function sectionText(title, text, cls) {
  if (!text) return null;
  return el("section", {}, el("h4", {text: title}), el("p", {class: cls || "", text}));
}

function buildCard(c) {
  const fit = c.fit.length ? el("div", {class: "fit"}, ...c.fit.flatMap(([k, v]) => [el("b", {text: k}), el("span", {text: v})])) : null;
  const sources = c.sources.length
    ? el("ul", {}, ...c.sources.map(s => el("li", {}, s.url
        ? el("a", {href: s.url, target: "_blank", rel: "noopener noreferrer", text: short(s.label, 110)})
        : el("span", {text: short(s.label, 110)}))))
    : el("p", {class: "more", text: "No source link on this card."});
  const more = Object.entries(c.more).map(([k, v]) => el("p", {class: "more"}, el("b", {text: k + ": "}), v));
  const verification = [c.status_note ? "Note: " + c.status_note : "", c.lead_reason ? "Why a lead: " + c.lead_reason : ""]
    .filter(Boolean).join(" ");

  return el("details", {class: "card", "data-id": c.id},
    el("summary", {},
      el("div", {class: "top"}, el("span", {class: "id", text: c.id}), badge(c.status)),
      el("h3", {text: c.name}),
      c.jarvis ? el("p", {class: "jarvis", text: "\u201C" + c.jarvis + "\u201D"}) : null,
      el("div", {class: "meta"},
        el("span", {}, c.area), dots(c.maturity), el("span", {class: "tag", text: "effort " + c.effort}),
        el("span", {class: "tag", text: "local: " + (LOCAL_LABEL[c.local_level] || "Other")}),
        el("span", {class: "tag", text: "fit: " + c.fit_level})),
    ),
    el("div", {class: "body"},
      sectionText("What it does", c.what, "def"),
      sectionText("Real world today", c.real_world),
      sectionText("Hardware", c.hardware),
      sectionText("Risks and safety", c.risks),
      sectionText("Runs locally (Mahiki)", c.local),
      fit ? el("section", {}, el("h4", {text: "Mahiki fit"}), fit) : null,
      el("section", {}, el("h4", {text: "Sources"}), sources),
      verification ? sectionText("Verification", verification) : null,
      c.licence ? sectionText("Licence", c.licence) : null,
      c.mahiki_status ? sectionText("Status in Mahiki", c.mahiki_status) : null,
      c.related.length ? sectionText("Related cards", c.related.join(", ")) : null,
      more.length ? el("section", {}, el("h4", {text: "More"}), ...more) : null,
      el("p", {class: "more", text: "From branch file: " + c.source}),
    ),
  );
}

function render() {
  const {cards} = DATA;
  const q = document.getElementById("q").value.trim().toLowerCase();
  const f = {
    area: document.getElementById("f-area").value, status: document.getElementById("f-status").value,
    mat: document.getElementById("f-mat").value, local: document.getElementById("f-local").value,
    fit: document.getElementById("f-fit").value, effort: document.getElementById("f-effort").value,
  };
  const shown = cards.filter(c => matches(c, q, f)).sort(sorter(document.getElementById("f-sort").value));
  document.getElementById("cards").replaceChildren(...shown.map(buildCard));
  document.getElementById("count").textContent = "Showing " + shown.length + " of " + cards.length + " cards";
  document.getElementById("empty").style.display = shown.length ? "none" : "block";
}

setup();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- main

def build(source_dir: Path | None, fetch: bool, branches: list[str]) -> tuple[str, dict]:
    warnings: list[str] = []
    files: list[tuple[str, Any]] = []
    branch_meta = []

    if source_dir is not None:
        for name, blob in read_folder(source_dir):
            try:
                files.append((name, json.loads(blob.decode("utf-8"))))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                warnings.append(f"{name}: not valid JSON ({exc}), skipped")
        branch_meta.append({"branch": str(source_dir), "sha": None})
    else:
        for branch in branches:
            sha, blobs = read_branch(branch, fetch, warnings)
            branch_meta.append({"branch": branch, "sha": sha})
            for path, blob in blobs:
                try:
                    files.append((f"{branch}:{path}", json.loads(blob.decode("utf-8"))))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    warnings.append(f"{branch}:{path}: not valid JSON ({exc}), skipped")

    cards, report = merge_cards(files)
    problems = warnings + report["problems"] + [f"duplicate {d}" for d in report["duplicates"]]
    meta = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ"),
        "branches": branch_meta,
        "files": report["files"],
        "problems": len(problems),
        "problem_list": problems,
    }
    return render_html(cards, meta), {"cards": cards, "report": report, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--source-dir", type=Path, help="read *.json from this folder instead of git")
    parser.add_argument("--no-fetch", action="store_true", help="do not git fetch; use existing origin refs")
    parser.add_argument("--branches", nargs="*", default=RESEARCH_BRANCHES, help="research branches to read")
    args = parser.parse_args(argv)

    html, result = build(args.source_dir, fetch=not args.no_fetch, branches=args.branches)
    cards = result["cards"]
    if not cards:
        print("No cards found. Nothing written.", file=sys.stderr)
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(html, encoding="utf-8")

    summary = summarise(cards)
    print(f"Wrote {args.output} ({len(html) // 1024} KB)")
    print(f"Cards: {summary['total']} total, {summary['not_confirmed']} not confirmed")
    for status in STATUSES:
        print(f"  {status}: {summary['by_status'][status]}")
    print("Per file:")
    for name, count in result["report"]["files"].items():
        print(f"  {name}: {count}")
    print(f"Problems: {len(result['problems'])}")
    for line in result["problems"][:20]:
        print(f"  - {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
