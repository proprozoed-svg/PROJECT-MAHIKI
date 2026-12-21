"""NEW attacks aimed at the builder's fixes on the PR #17 head (d92e5397, 3df7405d)."""
import json
import os
import time
import zipfile

import pytest

from .common import B, cli, journal_home, last_line, make_home, proof, read_backup
from mahiki.journal import verify


def test_n11_truncate_and_delete_head_is_laundered(tmp):
    """Fix 2 trusts the live .head when present. Deleting it too (one more `rm`) skips the check."""
    home = journal_home(tmp / "home")
    lines = (home / "auth.jsonl").read_text().splitlines(True)
    (home / "auth.jsonl").write_text("".join(lines[:3]))
    (home / "auth.jsonl.head").unlink()
    try:
        arc = B.create_backup(home, tmp / "bk"); res = f"kept, verify={B.verify_backups(arc)}"
    except B.BackupError as exc:
        res = f"refused: {exc}"; arc = None
    proof(f"auth.jsonl cut 5->3 lines AND .head deleted -> {res}")
    assert arc is None, "tail truncation is still laundered when the head is removed as well"


@pytest.mark.xfail(strict=True, reason="known gap: a writer of the LIVE data folder can rewrite journal and head; "
                   "the backup faithfully signs what is live. Needs journal heads signed by the server key.")
def test_n11b_truncate_and_rewrite_head(tmp):
    """The head is an unkeyed SHA-256 of the last line: an editor recomputes it in one line of Python."""
    import hashlib
    home = journal_home(tmp / "home")
    lines = (home / "auth.jsonl").read_text().splitlines(True)
    kept = lines[:3]
    (home / "auth.jsonl").write_text("".join(kept))
    last = kept[-1].rstrip("\n")
    (home / "auth.jsonl.head").write_text(json.dumps({"seq": 3, "hash": hashlib.sha256(last.encode()).hexdigest()}))
    try:
        arc = B.create_backup(home, tmp / "bk"); res = "kept"
    except B.BackupError as exc:
        res = f"refused: {exc}"; arc = None
    proof(f"auth.jsonl cut 5->3 and .head recomputed (no key needed) -> {res}")
    assert arc is None, "unkeyed head: truncation + recomputed head passes (needs a MAC or an external anchor)"


def test_n12_retention_junk_dated_tomorrow(tmp):
    """Fix 6 ignores names more than a day in the future and needs a real zip. Empty zips dated
    today+23h pass both checks."""
    home = journal_home(tmp / "home"); d = tmp / "bk"
    now = time.time()
    real = B.create_backup(home, d, clock=lambda: now)
    for i in range(3):
        name = f"mahiki-backup-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(now + 82800 + i))}.zip"
        with zipfile.ZipFile(d / name, "w"):
            pass
    gone = B.apply_retention(d, 3, now=now)
    proof(f"1 real backup + 3 EMPTY zips dated +23 h, keep 3 -> deleted {[p.name for p in gone]}; real exists={real.exists()}")
    assert real.exists()


def test_n13_plain_zip_accepted_when_passphrase_given(tmp):
    """Fix 3 checks the file NAME. An attacker who swaps x.zip.enc for a forged x.zip (or the operator who
    renames it) still gets a plain archive restored although a passphrase was given."""
    home = tmp / "home"; make_home(home)
    plain = B.create_backup(home, tmp / "bk")
    try:
        B.restore_backup(plain, tmp / "restored", passphrase="correct horse battery"); res = "restored"
    except B.BackupError as exc:
        res = f"refused: {exc}"
    r = cli(["backup", "verify", str(plain)], home, env_extra={"MAHIKI_BACKUP_PASSPHRASE": "correct horse battery"})
    proof(f"plain .zip given with a passphrase -> restore {res}; CLI verify: {last_line(r.stdout)}")
    assert res.startswith("refused"), "passphrase supplied but no encryption required: downgrade still possible"


def test_n14_partial_left_after_disk_full(tmp):
    """_write_private creates the partial with O_EXCL, then the write fails: nothing removes it."""
    import subprocess
    home = journal_home(tmp / "home")
    (home / "blob.bin").write_bytes(os.urandom(3 << 20))
    full = tmp / "full"; full.mkdir()
    if subprocess.run(["mount", "-t", "tmpfs", "-o", "size=1m", "tmpfs", str(full)]).returncode:
        import pytest; pytest.skip("no tmpfs")
    try:
        try:
            B.create_backup(home, full); res = "kept"
        except Exception as exc:  # noqa: BLE001
            res = f"{type(exc).__name__}: {exc}"
        left = os.listdir(full)
    finally:
        subprocess.run(["umount", str(full)])
    proof(f"backup into a full disk -> {res[:80]}; left behind: {left}")
    assert not left and res.startswith("BackupError")


def test_n15_symlinked_journal_head_read(tmp):
    """_read_live_head follows a symlinked .head. Harmless read, but a FIFO there hangs the backup."""
    home = journal_home(tmp / "home")
    (home / "auth.jsonl.head").unlink()
    os.mkfifo(home / "auth.jsonl.head")
    import subprocess, sys
    from .common import REPO
    code = f"import sys; sys.path.insert(0,{str(REPO)!r}); from mahiki import backup as B; B.create_backup({str(home)!r}, {str(tmp / 'bk')!r})"
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
        res = f"rc={r.returncode} {last_line(r.stderr)}"
        hung = False
    except subprocess.TimeoutExpired:
        res, hung = "hung > 10 s on the FIFO", True
    proof(f"auth.jsonl.head replaced by a FIFO -> {res}")
    assert not hung
