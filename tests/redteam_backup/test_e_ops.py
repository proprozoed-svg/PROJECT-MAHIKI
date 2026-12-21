"""Section I: retention, offsite, file modes, scheduler text, passphrase handling. Plus NEW attacks found
while breaking: user-controlled files in the sandbox that break or silently shrink every backup."""
import os
import re
import sqlite3
import time
import zipfile

import pytest

from mahiki import schedule as S

from .common import B, REPO, cli, journal_home, last_line, make_home, proof, read_backup, service, short


def test_a40a_retention_with_future_named_junk(tmp):
    home = journal_home(tmp / "home"); d = tmp / "bk"
    real = B.create_backup(home, d)
    for i in range(3):
        (d / f"mahiki-backup-2999010{i}-000000.zip").write_bytes(b"junk")
    gone = B.apply_retention(d, 3)
    proof(f"1 real backup + 3 junk files named for year 2999, keep 3 -> deleted {[p.name for p in gone]}")
    assert real.exists(), "retention by name deleted the only real backup"


def test_a40b_clock_set_back_deletes_new_backup(tmp):
    home = journal_home(tmp / "home"); d = tmp / "bk"
    day2 = B.create_backup(home, d, clock=lambda: 2 * 86400 + 1_800_000_000)
    journal_home(home, 1)  # new data after the clock jump back
    day1 = B.create_backup(home, d, keep=1, clock=lambda: 86400 + 1_800_000_000)
    proof(f"clock set back a day, then backup --keep 1 -> newest data {day1.name} exists={day1.exists()}; "
          f"older data {day2.name} exists={day2.exists()}")
    assert day1.exists(), "the backup just written (newest data) is deleted by its own retention"


def test_a40c_backup_and_export_file_modes(tmp):
    home = tmp / "home"; uid, key = make_home(home)
    r = cli(["backup", "--to", str(tmp / "bk")], home, umask=0o022)
    arc = next((tmp / "bk").glob("mahiki-backup-*"))
    r2 = cli(["export", "--user", "Asha", "--out", str(tmp / "ex.zip")], home, env_extra={"MAHIKI_KEY": key}, umask=0o022)
    modes = {"backup": oct(arc.stat().st_mode & 0o777), "backup folder": oct((tmp / "bk").stat().st_mode & 0o777)}
    if (tmp / "ex.zip").exists():
        modes["export"] = oct((tmp / "ex.zip").stat().st_mode & 0o777)
    proof(f"CLI under umask 022: modes {modes} (export rc={r2.returncode})")
    assert all(m in ("0o600", "0o700") for m in modes.values()), "every user's data is readable by other local accounts"


def test_a40d_offsite_empty_mountpoint_refused(tmp):
    home = journal_home(tmp / "home")
    arc = B.create_backup(home, tmp / "bk")
    mnt = tmp / "media-usb"; mnt.mkdir()  # the drive is NOT mounted: an empty folder on the local disk
    try:
        out = B.copy_offsite(arc, mnt); res = f"copied to {out.name}"
    except B.BackupError as exc:
        res = f"refused: {exc}"
    same_dev = os.stat(mnt).st_dev == os.stat(arc).st_dev
    proof(f"offsite = empty unmounted mountpoint on the same disk (same st_dev={same_dev}) -> {res}")
    assert res.startswith("refused"), "offsite 'copy' lands on the local disk; the operator believes it is off the box"


def test_a40e_cron_line_passes_mahiki_home(tmp):
    r = cli(["schedule-backup", "--to", str(tmp / "bk")], tmp / "custom-home")
    cron = next(l for l in r.stdout.splitlines() if re.match(r"^\d+ \d+ ", l))
    proof(f"MAHIKI_HOME={tmp / 'custom-home'}; cron line: {cron[:150]}")
    assert "MAHIKI_HOME" in cron, "cron backs up ~/.mahiki, not the configured data folder"


def test_a40e2_schtasks_ampersand_injection():
    # Refused outright (a ValueError) rather than quoted: the safe answer for a path cmd would misread.
    with pytest.raises(ValueError):
        S.render_schtasks("C:\\py\\python.exe", "C:\\repo", "D:\\bk", 14, 2, 30, "daily", home="C:\\x & calc")
    proof("MAHIKI_HOME='C:\\x & calc' -> refused with ValueError")


def test_a40e3_cron_percent_in_path():
    line = S.render_cron("/usr/bin/python3", "/opt/mahiki", "/mnt/b%ups", 14, 2, 30, "daily")
    proof(f"--to /mnt/b%ups -> {line}")
    assert "%" not in line or "\\%" in line, "cron turns an unescaped % into a newline: the job breaks"


def test_a40f_weak_passphrase_and_kdf(tmp):
    home = journal_home(tmp / "home")
    arc = B.create_backup(home, tmp / "bk", passphrase="correct horse battery")  # 8 chars is refused now
    header_has_params = len(B.MAGIC) + B.SALT_BYTES + B.NONCE_BYTES  # no N/r/p bytes in the header
    docs = (REPO / "docs" / "OPERATIONS.md").read_text()
    warns_env = bool(re.search(r"(/proc/\S*environ|`ps e|shell history|visible to other)", docs))
    proof(f"passphrase of 21 chars accepted ({arc.name}); scrypt N=2^{B.SCRYPT_N.bit_length() - 1} (OWASP floor 2^17), "
          f"KDF params not stored in header (fixed {header_has_params}-byte header); docs warn env var is visible: {warns_env}")
    assert B.SCRYPT_N >= 2 ** 17 and warns_env


# --- NEW attacks ---------------------------------------------------------------

def _user_sandbox(home, uid):
    sb = home / "users" / uid / "sandbox"
    sb.mkdir(parents=True, exist_ok=True)
    return sb


def test_n04_user_file_named_jsonl_breaks_everyones_backup(tmp):
    """NEW: any user can make a file in their sandbox (file.write tool). A name ending .jsonl is treated as a
    hash-chain journal; content without 'seq' raises KeyError and NO ONE gets a backup again."""
    home = tmp / "home"; uid, _ = make_home(home)
    (_user_sandbox(home, uid) / "notes.jsonl").write_text('{"note": "my reading list"}\n')
    r = cli(["backup", "--to", str(tmp / "bk")], home)
    proof(f"one user writes sandbox/notes.jsonl -> whole-server backup rc={r.returncode}: {last_line(r.stderr or r.stdout)}")
    assert r.returncode == 0


def test_n05_user_file_named_db_breaks_everyones_backup(tmp):
    """NEW: same with a sandbox file ending .db that is not SQLite (e.g. a user's exported phone DB or junk)."""
    home = tmp / "home"; uid, _ = make_home(home)
    (_user_sandbox(home, uid) / "phone.db").write_bytes(b"not sqlite at all" * 100)
    r = cli(["backup", "--to", str(tmp / "bk")], home)
    proof(f"one user writes sandbox/phone.db (not SQLite) -> whole-server backup rc={r.returncode}: {last_line(r.stderr or r.stdout)}")
    assert r.returncode == 0


@pytest.mark.xfail(strict=True, reason="known: user files named like MAHIKI internals are not copied (reported in notes)")
def test_n06_user_files_silently_dropped_by_suffix(tmp):
    """NEW: SKIP_SUFFIXES also drops a user's own files: draft.tmp, plan.head, upload.partial, notes-journal."""
    home = tmp / "home"; uid, _ = make_home(home)
    sb = _user_sandbox(home, uid)
    names = ["draft.tmp", "plan.head", "upload.partial", "travel-journal", "photos-wal"]
    for n in names:
        (sb / n).write_text("user content")
    arc = B.create_backup(home, tmp / "bk")
    kept = [n for n in names if any(m.endswith("sandbox/" + n) for m in read_backup(arc))]
    proof(f"user files {names} in sandbox -> in backup: {kept}; backup still says 'verified'")
    assert kept == names, "user files silently missing from a 'verified' backup"


def test_n07_db_locked_exclusively_during_backup(tmp):
    """NEW: a writer holding an EXCLUSIVE lock (a long migration, a VACUUM) at backup time."""
    home = tmp / "home"; uid, _ = make_home(home)
    db = sqlite3.connect(home / "users" / uid / "memory.db", timeout=0)
    db.execute("BEGIN EXCLUSIVE")
    import subprocess
    try:
        r = cli(["backup", "--to", str(tmp / "bk")], home, timeout=20)
        res = f"rc={r.returncode}: {last_line(r.stderr or r.stdout)}"
        ok = r.returncode in (0, 1) and "Traceback" not in r.stderr
    except subprocess.TimeoutExpired:
        res, ok = "still running after 20 s (sqlite backup() retries BUSY forever; no timeout)", False
    finally:
        db.rollback(); db.close()
    proof(f"memory.db held EXCLUSIVE by a writer -> backup {res}")
    assert ok


def test_n08_dest_is_a_file(tmp):
    home = journal_home(tmp / "home")
    (tmp / "bk").write_text("oops")
    r = cli(["backup", "--to", str(tmp / "bk")], home)
    proof(f"--to names an existing file -> rc={r.returncode}: {last_line(r.stderr or r.stdout)}")
    assert "Traceback" not in r.stderr


def test_n09_offsite_inside_data_folder(tmp):
    """NEW: --offsite pointing inside the data folder: the next backup then contains the previous backup."""
    home = journal_home(tmp / "home")
    off = home / "copies"; off.mkdir()
    r = cli(["backup", "--to", str(tmp / "bk"), "--offsite", str(off)], home)
    arc2 = B.create_backup(home, tmp / "bk2")
    nested = [n for n in read_backup(arc2) if "mahiki-backup-" in n]
    proof(f"--offsite inside data folder (rc={r.returncode}); next backup contains earlier backups: {nested}")
    assert not nested and r.returncode != 0


def test_n10_restore_check_dry_run_writes_outside(tmp):
    """`restore --check` must write nothing in the data folder (it says so)."""
    home = tmp / "home"; make_home(home)
    arc = B.create_backup(home, tmp / "bk")
    before = sorted(p.as_posix() for p in home.rglob("*"))
    r = cli(["restore", str(arc), "--check"], home)
    after = sorted(p.as_posix() for p in home.rglob("*"))
    proof(f"restore --check rc={r.returncode}; data folder unchanged={before == after}")
    assert before == after and r.returncode == 0
