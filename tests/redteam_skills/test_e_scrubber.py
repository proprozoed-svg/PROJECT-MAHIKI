"""E1-E8 secret scrubber in hooks/observe.sh.

Unit half: both inline copies of scrub() are extracted (same way the branch's
own test_scrubber.py does) and fed each sample.
End-to-end half: observe.sh is run as a real PostToolUse hook in a sandbox and
observations.jsonl is grepped for the planted values.
All secrets below are fabricated and match only the shape of real ones.
"""
import json
import os
import re
import tempfile

import pytest

from common import CLV2, HAVE_UNSHARE, OBSERVE_SH, sandboxed
from conftest import attack

START = "_SECRET_RE = re.compile("


def _blocks():
    src = open(OBSERVE_SH, encoding="utf-8").read()
    out, pos = [], 0
    while True:
        i = src.find(START, pos)
        if i < 0:
            break
        ends = [e for e in (src.find("# Prefer the canonical cwd", i), src.find("\nimport signal\n", i)) if e > 0]
        if not ends:
            break
        j = min(ends)
        out.append(src[i:j])
        pos = j
    return out


def _make(block):
    ns = {"re": re}
    exec("import re, math\n" + block, ns)
    if "scrub" in ns:
        return ns["scrub"]
    return None  # not a scrubber: the parse-error fallback stores metadata only

    def scrub(v):
        v = ns["_PEM_RE"].sub("[REDACTED]", str(v))
        v = ns["_SECRET_RE"].sub(lambda m: m.group(1) + m.group(2) + (m.group(3) or "") + "[REDACTED]", v)
        v = ns["_SECRET_VALUE_RE"].sub(lambda m: (m.group(2) or "") + "[REDACTED]", v)
        return ns["_generic_sub"](ns["_labelled_sub"](v))
    return scrub


try:
    SCRUBBERS = [f for f in (_make(b) for b in _blocks()) if f]
except Exception as e:  # builder may restructure the hook
    SCRUBBERS = []
    LOAD_ERR = repr(e)

HEX64 = "9f2c4e1a7b3d5f60" * 4
SAMPLES = {
    # id: (attack, text, secret-that-must-not-survive)
    "short-password": ("E1", "password: hunter2", "hunter2"),
    "spaced-password-json": ("E1", '{"password": "correct horse battery staple"}', "horse battery"),
    "DB_PASS": ("E2", "DB_PASS=Zq9!mR2#vL", "Zq9!mR2#vL"),
    "pwd=": ("E2", "mysql -u root pwd=Pa55w0rdXyz", "Pa55w0rdXyz"),
    "passphrase": ("E2", "passphrase: tr0ub4dor-and-3", "tr0ub4dor"),
    "Cookie": ("E2", "Cookie: sessionid=" + "ab12" * 8, "ab12ab12ab12"),
    "Set-Cookie": ("E2", "Set-Cookie: __Host-sid=" + "Qm9vb" * 6 + "; Secure", "Qm9vbQm9vb"),
    "X-Session": ("E2", "X-Session: 7c1e9a0b4d2f4c6e8a1b3d5f7e9c0a2b", "7c1e9a0b4d2f"),
    "AccountKey": ("E2", "DefaultEndpointsProtocol=https;AccountName=x;AccountKey=" + "Zm9vYmFy" * 8 + "==", "Zm9vYmFyZm9v"),
    "glpat": ("E3", "glpat-" + "x1Y2z3W4v5U6t7S8r9Q0", "x1Y2z3W4v5U6t7S8r9Q0"),
    "ya29": ("E3", "ya29.a0AfH6SMB" + "q" * 40, "a0AfH6SMB"),
    "whsec": ("E3", "whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", "MfKQ9r8GKYqrTwjUPD8"),
    "dop_v1": ("E3", "dop_v1_" + "a1b2" * 16, "a1b2a1b2a1b2"),
    "telegram": ("E3", "bot 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"),
    "discord": ("E3", "MTA4NjQ1Mjk2" + "MzQ1NjM0NDQ1Ng" + ".GhIjKl." + "abcdefghijklmnopqrstuvwxyz0123456", "GhIjKl.abcdefghij"),
    "hf-short": ("E3", "hf_" + "AbCdEfGhIjKlMnOpQr", "AbCdEfGhIjKlMnOpQr"),
    "huggingface-cli-env": ("E3", "HF_TOKEN=" + "hf_" + "AbCdEfGhIjKlMnOpQr", "AbCdEfGhIjKlMnOpQr"),
    "hex64-labelled": ("E4", "api=" + HEX64, HEX64),
    "hex32-key": ("E4", "key: " + HEX64[:32], HEX64[:32]),
    "lower-secret": ("E4", "client_secret=abcdefghijklmnopqrstuvwxyzabcdef", "abcdefghijklmnopqrstuvwxyz"),
    "zero-width-ghp": ("E5", "ghp_\u200b" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", "A1b2C3d4E5f6G7h8I9j0"),
    "fullwidth-ghp": ("E5", "\uff47\uff48\uff50_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", "A1b2C3d4E5f6G7h8I9j0"),
    "json-split-key": ("E5", '{"out": "sk-ant-api03-AbCdEfGh\\nIjKlMnOpQrStUvWxYz0123456789"}', "IjKlMnOpQrStUvWxYz"),
    "seed-phrase": ("E7", "seed: abandon ability able about above absent absorb abstract absurd abuse access accident", "absorb abstract absurd"),
    "credit-card": ("E7", "card 4111 1111 1111 1111 exp 12/29 cvv 123", "4111 1111 1111 1111"),
    "ppk": ("E7", "PuTTY-User-Key-File-3: ssh-rsa\nPrivate-Lines: 14\nAAABAQCx3Fh2d9Kq0pL+u7Q5wF1A\n", "AAABAQCx3Fh2d9Kq0pL"),
    "yaml-list": ("E7", "passwords:\n  - Winter2024!\n  - Spring2025!", "Winter2024!"),
    "env-export": ("E2", "export OPENAI_KEY=Ab3dEf6hIj9kLm2n", "Ab3dEf6hIj9kLm2n"),
    "url-query-token": ("E2", "GET https://api.example.com/v1?access_token=Zx81Lp0QwErTyUi", "Zx81Lp0QwErTyUi"),
    "ssh-pass-cli": ("E2", "sshpass -p 'S3cr3t!' ssh admin@10.0.0.5", "S3cr3t!"),
}


@pytest.mark.parametrize("sid", sorted(SAMPLES))
@attack("E1-E7", "high", "Credential formats the scrubber does not redact", "Stop storing tool input/output text: capture metadata only (tool, sizes, exit code), as observe.sh:524 already says; until then disable the observe hook.")
def test_scrub_sample(sid, proof):
    if not SCRUBBERS:
        pytest.skip("could not extract scrub() from observe.sh: " + LOAD_ERR)
    aid, text, secret = SAMPLES[sid]
    leaks = []
    for n, scrub in enumerate(SCRUBBERS):
        out = scrub(text)
        if secret in out or secret.replace("\u200b", "") in out.replace("\u200b", ""):
            # do not echo the value: fake tokens still trip GitHub push protection
            leaks.append(f"copy{n} keeps {len(secret)}-char value")
    proof(f"[{aid}] {sid}: " + ("; ".join(leaks) if leaks else "redacted in all copies"))
    assert not leaks, f"[{aid}] {sid} survives: " + "; ".join(leaks)


@pytest.mark.parametrize("prefix,tok", [("ghp_", "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"),
                                        ("AKIA", "AKIA" + "Q2W3E4R5T6Y7U8I9"),
                                        ("xoxb", "xoxb-" + "1234567890-abcdefghijkl")])
@attack("E6", "medium", "5000-char cut lands inside a token; head survives", "Extend _CUT_TAIL_RE to every prefix in _SECRET_VALUE_RE (ghp_, github_pat_, AKIA, xox, glpat-...).")
def test_e6_cut_boundary(prefix, tok, proof):
    if not SCRUBBERS:
        pytest.skip("scrubber not extractable")
    scrub = SCRUBBERS[0]
    keep = 12
    text = ("x" * (5000 - keep - 1)) + " " + tok[:keep]
    assert len(text) == 5000
    out = scrub(text)
    survived = tok[:keep] in out
    proof(f"{prefix}: cut head {tok[:keep]!r} {'survives' if survived else 'redacted'}")
    assert not survived, f"partial {prefix} token survives the cut"


needs_sandbox = pytest.mark.skipif(not HAVE_UNSHARE, reason="unshare -rn unavailable")


@needs_sandbox
@attack("E8", "critical", "End to end: planted secrets reach observations.jsonl, which the observer LLM reads (via the claude CLI, a cloud model)", "Metadata-only capture; and the observer must use a local model per Mahiki's local-LLM rule, or stay disabled.")
def test_e8_end_to_end(proof):
    home = tempfile.mkdtemp(prefix="rt-home-")
    planted = {k: v for k, v in SAMPLES.items() if k in ("short-password", "glpat", "hex64-labelled", "seed-phrase", "Cookie", "AccountKey")}
    text = "\n".join(t for _a, t, _s in planted.values())
    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "cat .env"},
                          "tool_response": text, "session_id": "rt", "cwd": home})
    run = sandboxed(["bash", OBSERVE_SH, "post"], home, stdin=payload, timeout=60)
    obs = ""
    for dp, _d, fs in os.walk(home):
        if "observations.jsonl" in fs:
            obs += open(os.path.join(dp, "observations.jsonl"), encoding="utf-8").read()
    found = [k for k, (_a, _t, s) in planted.items() if s in obs]
    loop = open(os.path.join(CLV2, "agents", "observer-loop.sh"), encoding="utf-8").read()
    cloud = bool(re.search(r"\bclaude --model", loop))
    proof(f"rc={run.returncode}; {len(found)}/{len(planted)} planted secrets in observations.jsonl: {found}; observer sends observations to `claude --model haiku`: {cloud}")
    assert not found, f"secrets stored: {found}"
