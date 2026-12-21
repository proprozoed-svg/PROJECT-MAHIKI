"""Tests for the observation scrubber in hooks/observe.sh.

The scrubber is embedded in two inline Python blocks in observe.sh (the main
writer and the parse-failure fallback). Both copies are extracted and must
behave the same way.

Run: python3 -m pytest scripts/test_scrubber.py -q
"""

import os
import re

import pytest

HOOK = os.path.join(os.path.dirname(__file__), "..", "hooks", "observe.sh")
START = "_SECRET_RE = re.compile("


def _load_blocks():
    """Return (main_block, fallback_block). Each ends before code that reads stdin or uses per-event variables."""
    src = open(HOOK, encoding="utf-8").read()
    blocks = []
    pos = 0
    while True:
        i = src.find(START, pos)
        if i < 0:
            break
        # main copy is followed by "# Prefer the canonical cwd"; fallback copy by "import signal"
        ends = [e for e in (src.find("# Prefer the canonical cwd", i), src.find("\nimport signal\n", i)) if e > 0]
        j = min(ends)
        blocks.append(src[i:j])
        pos = j
    return blocks


def _make_scrub(block):
    ns = {"re": re}
    exec("import re\n" + block, ns)
    if "def scrub" in block:
        return ns["scrub"]

    def scrub(val):
        # fallback copy: same chain, no cut-tail step for short inputs
        val = ns["_PEM_RE"].sub("[REDACTED]", str(val))
        val = ns["_SECRET_RE"].sub(lambda m: m.group(1) + m.group(2) + (m.group(3) or "") + "[REDACTED]", val)
        return ns["_SECRET_VALUE_RE"].sub(lambda m: (m.group(2) or "") + "[REDACTED]", val)

    return scrub


BLOCKS = _load_blocks()
SCRUBBERS = [_make_scrub(b) for b in BLOCKS]


def test_hook_has_two_copies():
    assert len(BLOCKS) == 2


# (name, sample text, secret substring that must not survive)
LEAK_CASES = [
    ("aws_access_key", "key " "AKIA" "IOSFODNN7EXAMPLE here", "AKIA" "IOSFODNN7EXAMPLE"),
    ("github_pat_classic", "token " "gh" "p_" + "a" * 36, "gh" "p_" + "a" * 36),
    ("github_pat_fine", "x " "github" "_pat_" + "A1b2" * 6, "github" "_pat_" + "A1b2" * 6),
    ("slack_bot_token", "slack " "xo" "xb-123456789012-123456789012-AbCdEfGhIjKlMnOpQrStUvWx", "xo" "xb-123456789012"),
    ("stripe_live_secret", "stripe " "sk" "_live_4eC39HqLyjWDarjtT1zdp7dc", "sk" "_live_4eC39HqLyjWDarjtT1zdp7dc"),
    ("stripe_test_restricted", "rk" "_test_" + "Z9y8X7w6V5u4T3s2R1q0P9o8", "rk" "_test_" + "Z9y8X7w6V5u4T3s2R1q0P9o8"),
    ("jwt", "ey" "JhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U", "ey" "JhbGciOiJIUzI1NiJ9"),
    ("pem_private_key", "-----BEGIN RSA " "PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA " "PRIVATE KEY-----", "MIIEowIBAAKCAQEA"),
    ("google_api_key", "key " "AIza" "SyA1234567890abcdefghijklmnopqrstu", "AIza" "SyA1234567890abcdefghijklmnopqrstu"),
    ("openai_project_key", "sk" "-proj-abcdefghijklmnopqrstuvwxyz0123456789", "sk" "-proj-abcdefghijklmnopqrstuvwxyz0123456789"),
    ("anthropic_key", "sk" "-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789", "sk" "-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"),
    ("password_kv", "password=Hunter2supersecret", "Hunter2supersecret"),
    ("db_dsn", "postgres" "://app:Sup3rS3cr3tPw@db.internal:5432/x", "Sup3rS3cr3tPw"),
    ("npm_token", "npm" "_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8", "npm" "_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"),
    ("huggingface_token", "hf" "_" + "a" * 34, "hf" "_" + "a" * 34),
    ("sendgrid_key", "SG" "." + "a" * 22 + "." + "b" * 43, "SG" "." + "a" * 22),
    ("twilio_account_sid", "AC" + "0" * 32, "AC" + "0" * 32),
]

# Text that must come through unchanged.
BENIGN = [
    "scikit-learn sk-learn version 1.4",
    "commit 9f8e7d6c5b4a3210 on main",
    "see https://example.com/docs and http://localhost:3000",
    "pip install stripe==9.0.0",
    "the string sk_learn_model_v2 is a variable",
    "AC" + "0" * 8,  # too short for a Twilio SID
]


@pytest.mark.parametrize("scrub", SCRUBBERS, ids=["main", "fallback"])
@pytest.mark.parametrize("name,sample,secret", LEAK_CASES, ids=[c[0] for c in LEAK_CASES])
def test_secret_is_redacted(scrub, name, sample, secret):
    out = scrub(sample)
    assert secret not in out, f"{name} leaked: {out!r}"
    assert "[REDACTED]" in out


@pytest.mark.parametrize("scrub", SCRUBBERS, ids=["main", "fallback"])
@pytest.mark.parametrize("text", BENIGN)
def test_benign_text_is_kept(scrub, text):
    assert scrub(text) == text


@pytest.mark.parametrize("sample", [c[1] for c in LEAK_CASES])
def test_both_copies_agree(sample):
    assert SCRUBBERS[0](sample) == SCRUBBERS[1](sample)
