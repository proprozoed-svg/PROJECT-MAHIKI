"""Sections B, C (backup side), E and G: attacks on the live data folder at backup time."""
import io
import json
import os
import resource
import subprocess
import sys
import threading
import time
import zipfile
from contextlib import redirect_stdout

import pytest

from .common import B, REPO, cli, journal_home, last_line, make_home, proof, read_backup, service, short
from mahiki.journal import verify


def _try_backup(home, dest, **kw):
    try:
        return "kept", B.create_backup(home, dest, **kw)
    except B.BackupError as exc:
        return "BackupError", str(exc)
    except Exception as exc:  # noqa: BLE001
        return type(exc).__name__, str(exc)


# --- B. symlinks and hardlinks in or around the data folder ------------------

def test_a09_symlink_in_data_folder_reported(tmp):
    home = tmp / "home"; uid, _ = make_home(home)
    secret = tmp / "outside-secret.txt"; secret.write_text("TOP SECRET")
    os.symlink(secret, home / "users" / uid / "notes.txt")
    os.symlink("/", home / "users" / uid / "rootlink")
    buf = io.StringIO()
    with redirect_stdout(buf):
        kind, out = _try_backup(home, tmp / "bk")
    members = read_backup(out) if kind == "kept" else {}
    followed = any(b"TOP SECRET" in v for v in members.values())
    mentioned = [n for n in members if "notes.txt" in n or "rootlink" in n]
    r = cli(["backup", "--to", str(tmp / "bk2")], home)
    proof(f"file symlink + dir symlink in data folder -> {kind}; followed={followed}; "
          f"in archive={mentioned}; CLI says: {short(r.stdout)}")
    assert not followed
    said = (r.stdout + r.stderr).replace(str(tmp), "<tmp>").lower()
    assert "symlink" in said, "symlinks are skipped silently (data the user thinks is backed up is missing)"


def test_a10_hardlink_to_outside_file_refused(tmp):
    home = tmp / "home"; uid, _ = make_home(home)
    secret = tmp / "shadow-copy"; secret.write_text("root:HASHED:...")
    os.link(secret, home / "users" / uid / "settings.bak")
    kind, out = _try_backup(home, tmp / "bk")
    leaked = kind == "kept" and any(b"root:HASHED" in v for v in read_backup(out).values())
    proof(f"hardlink (nlink=2) to a file outside the data folder -> {kind}; outside content in backup: {leaked}")
    assert not leaked, "hardlinked outside file is copied into the backup without a word"


def test_a11_planted_partial_symlink_in_backup_folder(tmp):
    home = journal_home(tmp / "home")
    dest = tmp / "bk"; dest.mkdir()
    victim = tmp / "victim.txt"; victim.write_text("precious")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(1000))
    os.symlink(victim, dest / f".mahiki-backup-{stamp}.zip.partial")
    kind, out = _try_backup(home, dest, clock=lambda: 1000)
    now = victim.read_bytes()[:4]
    proof(f"symlink .mahiki-backup-{stamp}.zip.partial -> victim.txt; backup {kind}; victim now starts {now!r}")
    assert victim.read_bytes() == b"precious", "backup wrote the zip THROUGH the planted symlink"


def test_a12_planted_partial_symlink_in_offsite_folder(tmp):
    home = journal_home(tmp / "home")
    arc = B.create_backup(home, tmp / "bk")
    off = tmp / "usb"; off.mkdir()
    victim = tmp / "victim2.txt"; victim.write_text("precious")
    os.symlink(victim, off / f".{arc.name}.partial")
    try:
        B.copy_offsite(arc, off)
        res = "copied"
    except Exception as exc:  # noqa: BLE001
        res = f"{type(exc).__name__}: {exc}"
    proof(f"symlink in offsite folder at .{arc.name}.partial -> {res}; victim now starts {victim.read_bytes()[:4]!r}")
    assert victim.read_bytes() == b"precious", "shutil.copyfile followed the planted symlink and overwrote the victim"


def test_a13_backup_folder_symlinked_into_home(tmp):
    home = journal_home(tmp / "home")
    (home / "backups").mkdir()
    link = tmp / "bklink"; os.symlink(home / "backups", link)
    kind, first = _try_backup(home, link, clock=lambda: 1000)
    if kind != "kept":
        proof(f"--to is a symlink into the data folder -> {kind}: {first}")
        assert kind == "BackupError"
        return
    second = B.create_backup(home, link, clock=lambda: 2000)
    names = list(read_backup(second))
    proof(f"--to is a symlink into the data folder; 2nd backup members: {names}")
    assert not any("mahiki-backup-" in n for n in names)


# --- C. resources --------------------------------------------------------------

PEAK = r"""
import os, sys, resource, json
sys.path.insert(0, sys.argv[1])
from mahiki import backup as B
op, home, dest, size = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
pw = "correct horse battery" if "enc" in op else None
if op.startswith("backup"):
    B.create_backup(home, dest, passphrase=pw)
else:
    arc = sorted(os.listdir(dest))[-1]
    B.restore_backup(os.path.join(dest, arc), home + "-restored", passphrase=pw)
print(json.dumps({"peak_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}))
"""


@pytest.mark.parametrize("enc", [False, True])
def test_a17_peak_ram_vs_data_size(tmp, enc):
    size = 96 << 20  # 96 MiB of incompressible data, the worst case for a zip
    home = journal_home(tmp / "home")
    with open(home / "photo.bin", "wb") as fh:
        fh.write(os.urandom(size))
    base = json.loads(subprocess.run([sys.executable, "-c", "import resource,json;print(json.dumps({'peak_mib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}))"],
                                     capture_output=True, text=True).stdout)["peak_mib"]
    tag = "enc" if enc else "plain"
    out = {}
    for op in (f"backup-{tag}", f"restore-{tag}"):
        r = subprocess.run([sys.executable, "-c", PEAK, str(REPO), op, str(home), str(tmp / "bk"), str(size)],
                           capture_output=True, text=True, timeout=600)
        assert r.returncode == 0, r.stderr[-500:]
        out[op] = json.loads(r.stdout.strip().splitlines()[-1])["peak_mib"] - base
    ratio = {k: round(v / (size >> 20), 2) for k, v in out.items()}
    worst = max(ratio.values())
    proof(f"96 MiB data, {tag}: peak RSS over baseline {{{', '.join(f'{k}: {v:.0f} MiB' for k, v in out.items())}}}; "
          f"x data size {ratio}; a 1.9 GB backup would need ~{worst * 1.9:.1f} GB")
    assert worst * 1.9 < 3.0, "on a 4 GB box a 1.9 GB backup/restore will not fit in RAM"


def test_a18_data_over_limit_message_names_limit(tmp, monkeypatch):
    monkeypatch.setattr(B, "MAX_RESTORE_BYTES", 1 << 20)
    home = journal_home(tmp / "home")
    (home / "big.bin").write_bytes(os.urandom(2 << 20))
    kind, msg = _try_backup(home, tmp / "bk")
    proof(f"data 2 MiB, limit 1 MiB -> {kind}: {msg}")
    assert kind == "BackupError" and "limit" in msg


def test_a19_export_reads_everything_before_size_check(tmp, monkeypatch):
    import tracemalloc
    from mahiki import export as E
    home = tmp / "home"; uid, key = make_home(home)
    svc = service(home)
    try:
        user = svc.users.get(uid)
        with svc.workspaces.locked(uid) as ws:
            chat = ws.history.create()  # a stored fact holds 1,000 characters at most, a chat can still get this big
            for i in range(40):
                ws.history.append(chat, "x" * 100_000 + str(i), "ok")
        monkeypatch.setattr(E, "MAX_EXPORT_BYTES", 1 << 20)
        tracemalloc.start()
        try:
            svc.export_user(user)
            res = "built"
        except Exception as exc:  # noqa: BLE001
            res = f"{type(exc).__name__}: {str(exc)[:70]}"
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    finally:
        svc.close()
    proof(f"user with ~4 MB of chats, cap 1 MiB -> {res}; Python heap peak before refusal {peak / 2**20:.1f} MiB")
    assert peak < 2 * (1 << 20), "export reads the whole user into RAM before checking the cap (one GET per user-sized RAM spike, no rate limit)"


# --- E. journals ---------------------------------------------------------------

def test_a26_truncated_journal_refused(tmp):
    home = journal_home(tmp / "home")
    lines = (home / "auth.jsonl").read_text().splitlines(True)
    (home / "auth.jsonl").write_text("".join(lines[:3]))
    live = verify(home / "auth.jsonl")
    kind, out = _try_backup(home, tmp / "bk")
    after = B.verify_backups(out) if kind == "kept" else out
    proof(f"auth.jsonl cut from 5 to 3 lines; live verify={live}; backup {kind}; backup verify {after}")
    assert kind != "kept", "backup launders a truncated journal: writes a fresh matching .head"


def test_a27_missing_head_reported(tmp):
    home = journal_home(tmp / "home")
    (home / "auth.jsonl.head").unlink()
    r = cli(["backup", "--to", str(tmp / "bk")], home)
    proof(f".head deleted; CLI rc={r.returncode}: {short(r.stdout + r.stderr)}")
    said = (r.stdout + r.stderr).replace(str(tmp), "<tmp>").lower()
    assert "head" in said, "no word that tail loss can no longer be detected"


def test_a28_audit_jsonl_does_not_break_backup(tmp):
    home = tmp / "home"; make_home(home, audit=True)
    kind, out = _try_backup(home, tmp / "bk")
    r = cli(["backup", "--to", str(tmp / "bk2")], home)
    proof(f"user with one real gateway audit line -> {kind} {out if kind != 'kept' else ''}; "
          f"CLI rc={r.returncode} last line: {last_line(r.stderr or r.stdout)}")
    assert kind == "kept" and r.returncode == 0


def test_a29_half_line_cut_and_chain_continues(tmp):
    home = tmp / "home"; uid, key = make_home(home)
    j = home / "users" / uid / "journal.jsonl"
    with open(j, "ab") as fh:
        fh.write(b'{"seq": 99, "half')
    arc = B.create_backup(home, tmp / "bk")
    target = tmp / "restored"
    B.restore_backup(arc, target)
    svc = service(target)
    try:
        user = svc.users.get(uid)
        svc.chat(user, "one more event")
    finally:
        svc.close()
    res = verify(target / "users" / uid / "journal.jsonl")
    proof(f"half-written journal line at backup time; after restore + 1 chat, verify={res}")
    assert res[0]


def test_a30_non_utf8_journal_is_backup_error(tmp):
    home = journal_home(tmp / "home")
    with open(home / "auth.jsonl", "ab") as fh:
        fh.write(b'{"seq": 6, "x": "\xff\xfe"}\n')
    kind, msg = _try_backup(home, tmp / "bk")
    proof(f"0xFF byte in auth.jsonl -> {kind}: {msg[:90]}")
    assert kind == "BackupError" and "auth.jsonl" in msg


# --- G. backup while things change -----------------------------------------------

def test_a37_backup_under_concurrent_chats(tmp):
    home = tmp / "home"; uid, key = make_home(home)
    svc = service(home)
    stop = threading.Event()
    errors = []

    user = svc.users.get(uid)

    def chatter(n):
        while not stop.is_set():
            try:
                svc.chat(user, f"thread {n} says hi")
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc)); return

    threads = [threading.Thread(target=chatter, args=(i,)) for i in range(10)]
    for t in threads: t.start()
    results = []
    try:
        time.sleep(0.3)
        for _ in range(3):
            results.append(_try_backup(home, tmp / "bk"))
    finally:
        stop.set()
        for t in threads: t.join()
        svc.close()
    kinds = [k for k, _ in results]
    detail = [str(o)[:120] for k, o in results if k != "kept"]
    restored_ok = None
    if kinds[-1] == "kept":
        target = tmp / "r"; B.restore_backup(results[-1][1], target)
        s2 = service(target)
        try:
            restored_ok = s2.login("Asha", key)["user"]["name"] == "Asha"
        finally:
            s2.close()
    proof(f"3 backups while 10 threads chat: {kinds} {detail}; chat errors {errors[:1]}; restored+login {restored_ok}")
    assert all(k == "kept" for k in kinds) and restored_ok


def test_a37b_user_folder_vanishes_mid_backup(tmp, monkeypatch):
    """Delete-user race. There is no delete-user command on this branch, so the folder is removed the way
    one would remove it (rm -r) at the moment the backup walks it."""
    import shutil
    import sqlite3
    home = tmp / "home"; make_home(home); bid, _ = make_home(home, "Bilal")
    victim = home / "users" / bid
    real = sqlite3.connect
    fired = []

    def connect(target, *a, **k):
        if str(victim) in str(target) and not fired:
            fired.append(1)
            conn = real(target, *a, **k)
            shutil.rmtree(victim)  # gone after the walk listed its files
            return conn
        return real(target, *a, **k)

    monkeypatch.setattr(B.sqlite3, "connect", connect)
    kind, msg = _try_backup(home, tmp / "bk")
    proof(f"user folder removed while backup walks it -> {kind}: {str(msg)[:110]}")
    assert kind in ("kept", "BackupError"), f"raw {kind} escapes"


def _tmpfs(path, size):
    path.mkdir()
    r = subprocess.run(["mount", "-t", "tmpfs", "-o", f"size={size}", "tmpfs", str(path)], capture_output=True)
    if r.returncode:
        pytest.skip("cannot mount a tmpfs here: " + r.stderr.decode()[:80])
    return path


def _umount(path):
    subprocess.run(["umount", str(path)], capture_output=True)


def test_a38_disk_full_backup_folder(tmp):
    home = journal_home(tmp / "home")
    (home / "blob.bin").write_bytes(os.urandom(3 << 20))
    full = _tmpfs(tmp / "full", "1m")
    try:
        r = cli(["backup", "--to", str(full)], home)
        left = os.listdir(full)
    finally:
        _umount(full)
    proof(f"backup to a 1 MiB tmpfs, 3 MiB data -> rc={r.returncode}: {last_line(r.stderr or r.stdout)}; left in folder: {left}")
    assert r.returncode in (1, 2) and "Traceback" not in r.stderr and not left


def test_a38b_disk_full_offsite(tmp):
    home = journal_home(tmp / "home")
    (home / "blob.bin").write_bytes(os.urandom(3 << 20))
    full = _tmpfs(tmp / "usb", "1m")
    try:
        r = cli(["backup", "--to", str(tmp / "bk"), "--offsite", str(full)], home)
        left = os.listdir(full)
    finally:
        _umount(full)
    proof(f"offsite to a 1 MiB tmpfs -> rc={r.returncode}: {last_line(r.stderr or r.stdout)}; left: {left}")
    assert r.returncode in (1, 2) and "Traceback" not in r.stderr and not left


def test_a38c_disk_full_restore(tmp):
    home = journal_home(tmp / "home")
    (home / "blob.bin").write_bytes(os.urandom(3 << 20))
    arc = B.create_backup(home, tmp / "bk")
    full = _tmpfs(tmp / "small", "1m")
    try:
        target = full / "mahiki"
        r = cli(["restore", str(arc)], target)
        left = [x for x in os.listdir(full) if x != ".mahiki.lock"]  # the lock file is kept on purpose
    finally:
        _umount(full)
    proof(f"restore onto a 1 MiB tmpfs -> rc={r.returncode}: {last_line(r.stderr or r.stdout)}; left: {left}")
    assert r.returncode in (1, 2) and "Traceback" not in r.stderr and not left


def test_a38d_disk_full_staging_tmp(tmp):
    """NEW: TMPDIR (where create_backup stages two full copies) is the small disk, not --to."""
    home = journal_home(tmp / "home")
    (home / "blob.bin").write_bytes(os.urandom(3 << 20))
    full = _tmpfs(tmp / "tmpfull", "1m")
    try:
        r = cli(["backup", "--to", str(tmp / "bk")], home, env_extra={"TMPDIR": str(full)})
        left = os.listdir(full)
    finally:
        _umount(full)
    proof(f"TMPDIR on a 1 MiB tmpfs -> rc={r.returncode}: {last_line(r.stderr or r.stdout)}; left: {left}")
    assert r.returncode in (1, 2) and "Traceback" not in r.stderr and not left
