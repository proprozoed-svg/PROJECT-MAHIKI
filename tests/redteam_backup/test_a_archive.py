"""Sections A, C (archive side) and D of the attack plan: hostile archives fed to restore/verify."""
import hashlib
import json
import os
import struct
import zipfile

import pytest

from .common import B, forged_backup, manifest_for, proof, tree, zip_of


def _extract(raw, root):
    """Run the module's own extractor. Returns ('accepted'|'BackupError'|<other exc type>, message)."""
    root.mkdir(exist_ok=True)
    try:
        B._extract(raw, root)
        return "accepted", ""
    except B.BackupError as exc:
        return "BackupError", str(exc)
    except Exception as exc:  # noqa: BLE001 - any other type is itself a finding
        return type(exc).__name__, str(exc)


# --- A. names ---------------------------------------------------------------

@pytest.mark.parametrize("name", ["data/../../x", "/etc/x", "C:/x", "data\\..\\x", "data/../x"])
def test_a01_zip_slip_names_refused(tmp, name):
    raw = zip_of([(name, b"pwn")], manifest_for({}))
    kind, msg = _extract(raw, tmp / "stage")
    outside = [p for p in tmp.rglob("*") if p.name == "x"]
    proof(f"member {name!r} -> {kind}: {msg}; files outside stage: {outside}")
    assert kind == "BackupError" and not outside


def test_a02_ntfs_stream_name_refused(tmp):
    raw = forged_backup({"x.db:evil": b"hi"})
    kind, msg = _extract(raw, tmp / "s")
    proof(f"member 'data/x.db:evil' -> {kind} {msg}; written: {tree(tmp / 's')}")
    assert kind == "BackupError", "':' in a name is accepted; on Windows it writes an alternate data stream"


@pytest.mark.parametrize("rel", ["CON", "aux.json", "nul", "a. ", "b "])
def test_a03_windows_reserved_names_refused(tmp, rel):
    raw = forged_backup({rel: b"hi"})
    kind, msg = _extract(raw, tmp / "s")
    proof(f"member {('data/' + rel)!r} -> {kind} {msg}")
    assert kind == "BackupError", f"reserved/trailing-dot name {rel!r} accepted"


def test_a04_case_collision_refused(tmp):
    raw = forged_backup({"settings.json": b"lower", "Settings.json": b"UPPER"})
    kind, msg = _extract(raw, tmp / "s")
    proof(f"data/settings.json + data/Settings.json -> {kind} {msg} (on Windows/macOS one overwrites the other)")
    assert kind == "BackupError", "case-colliding names accepted"


def test_a05_unicode_nfc_nfd_collision_refused(tmp):
    nfc, nfd = "caf\u00e9.txt", "cafe\u0301.txt"
    raw = forged_backup({nfc: b"nfc", nfd: b"nfd"})
    kind, msg = _extract(raw, tmp / "s")
    proof(f"NFC and NFD forms of cafe.txt -> {kind} {msg} (on macOS these are one file)")
    assert kind == "BackupError", "NFC/NFD duplicate names accepted"


@pytest.mark.parametrize("order", ["file-then-child", "dir-then-file"])
def test_a06_file_dir_collision_is_backup_error(tmp, order):
    if order == "file-then-child":
        members = [("data/a", b"1"), ("data/a/b", b"2")]
    else:
        members = [("data/a/b", b"2"), ("data/a", b"1")]
    kind, msg = _extract(zip_of(members, manifest_for({})), tmp / "s")
    proof(f"{order}: {kind}: {msg}")
    assert kind == "BackupError", f"raw {kind} escapes (CLI prints a traceback)"


def test_a07_dot_segment_duplicate_refused_before_write(tmp):
    files = {"auth.jsonl": b"real\n"}
    raw = forged_backup(files, extra_members=[("data/./auth.jsonl", b"shadow\n")])
    writes = []
    real_open = B.Path.open

    def spy(self, mode="r", *a, **k):
        if "w" in mode:
            writes.append(self.as_posix().split("/s/")[-1])
        return real_open(self, mode, *a, **k)

    B.Path.open = spy
    try:
        kind, msg = _extract(raw, tmp / "s")
    finally:
        B.Path.open = real_open
    proof(f"data/auth.jsonl + data/./auth.jsonl -> {kind} {msg}; writes before refusal: {writes}")
    assert kind == "BackupError" and len(writes) <= 1, "'./' alias passes the name check; same file written twice"


def test_a08_symlink_member_refused(tmp):
    raw = zip_of([("data/link", b"/etc/passwd")], manifest_for({}), mode_of={"data/link": 0o120777})
    kind, msg = _extract(raw, tmp / "s")
    proof(f"symlink member -> {kind}: {msg}")
    assert kind == "BackupError"


# --- C. bombs (archive side) -------------------------------------------------

def _lie_about_size(raw: bytes, name: str, fake: int) -> bytes:
    """Rewrite the uncompressed size of `name` in both the local and central headers."""
    b = bytearray(raw)
    enc = name.encode()
    i = b.find(b"PK\x03\x04")
    while i != -1:
        n, m = struct.unpack_from("<HH", b, i + 26)
        if bytes(b[i + 30:i + 30 + n]) == enc:
            struct.pack_into("<I", b, i + 22, fake)
        i = b.find(b"PK\x03\x04", i + 4)
    i = b.find(b"PK\x01\x02")
    while i != -1:
        n = struct.unpack_from("<H", b, i + 28)[0]
        if bytes(b[i + 46:i + 46 + n]) == enc:
            struct.pack_into("<I", b, i + 24, fake)
        i = b.find(b"PK\x01\x02", i + 4)
    return bytes(b)


def test_a14_lying_header_bomb_stops_with_backup_error(tmp, monkeypatch):
    monkeypatch.setattr(B, "MAX_RESTORE_BYTES", 1 << 20)  # 1 MiB stands in for 2 GiB
    body = b"\0" * (8 << 20)
    raw = _lie_about_size(forged_backup({"big.bin": body}), "data/big.bin", 1000)
    kind, msg = _extract(raw, tmp / "s")
    left = [p for p in (tmp / "s").rglob("*") if p.is_file()]
    proof(f"8 MiB member, header says 1000 B, limit 1 MiB -> {kind}: {msg[:90]}; files left: {len(left)}")
    assert kind == "BackupError", f"raw {kind} instead of a BackupError"


def test_a14b_honest_bomb_stops_at_limit(tmp, monkeypatch):
    monkeypatch.setattr(B, "MAX_RESTORE_BYTES", 1 << 20)
    raw = forged_backup({"big.bin": b"\0" * (8 << 20)})
    kind, msg = _extract(raw, tmp / "s")
    proof(f"8 MiB member (honest header), limit 1 MiB -> {kind}: {msg}")
    assert kind == "BackupError"


def test_a15_many_empty_members_refused_before_writing(tmp):
    members = [(f"data/{i}", b"") for i in range(20000)]
    kind, msg = _extract(zip_of(members, manifest_for({})), tmp / "s")
    written = sum(1 for _ in (tmp / "s").rglob("*"))
    proof(f"20,000 empty members -> {kind}: {msg[:60]}; files written before refusal: {written}")
    assert kind == "BackupError" and written <= 100, "no member-count limit: everything is written first"


def test_a16_deep_nesting_refused(tmp):
    deep = "data/" + "/".join(["a"] * 5000) + "/f"
    kind, msg = _extract(zip_of([(deep, b"x")], manifest_for({})), tmp / "s")
    proof(f"5,000-level path -> {kind}: {msg[:80]}")
    assert kind == "BackupError", f"raw {kind} (no depth/length limit)"


def test_n01_corrupt_deflate_stream_is_backup_error(tmp):
    """NEW: one flipped byte inside compressed data. A bit-rotted USB stick does this."""
    raw = bytearray(forged_backup({"users.db": os.urandom(1) + b"A" * 50000}))
    i = raw.find(b"data/users.db") + len("data/users.db") + 20
    raw[i] ^= 0xFF
    kind, msg = _extract(bytes(raw), tmp / "s")
    proof(f"flipped byte in compressed member -> {kind}: {msg[:80]}")
    assert kind == "BackupError", f"raw {kind}: restore/verify crash with a traceback"


def test_n02_verify_folder_survives_one_bad_file(tmp):
    """NEW: `backup verify FOLDER` must report every file even if one is bit-rotted."""
    from .common import journal_home
    home = journal_home(tmp / "h")
    good = B.create_backup(home, tmp / "d", clock=lambda: 1_000_000)
    bad = tmp / "d" / "mahiki-backup-19700101-000000.zip"
    raw = bytearray(good.read_bytes())
    i = raw.find(b"data/auth.jsonl") + len("data/auth.jsonl") + 10
    raw[i] ^= 0xFF
    bad.write_bytes(bytes(raw))
    try:
        results = B.verify_backups(tmp / "d")
        outcome = f"results={results}"
    except Exception as exc:  # noqa: BLE001
        outcome = f"crashed: {type(exc).__name__}: {exc}"
        results = None
    proof(f"folder with 1 good + 1 bit-rotted backup -> {outcome[:160]}")
    assert results is not None, "one bad file aborts verification of the whole folder"


# --- D. manifest and archive tampering ---------------------------------------

def _real_backup(tmp):
    from .common import make_home
    home = tmp / "home"
    uid, key = make_home(home)
    return home, B.create_backup(home, tmp / "bk"), uid, key


def test_a20_byte_change_with_recomputed_manifest_refused(tmp):
    from .common import read_backup, rewrite_backup
    home, archive, uid, key = _real_backup(tmp)
    files = read_backup(archive)
    rel = next(n for n in files if n.endswith(f"{uid}/memory.db"))[5:]
    import sqlite3
    p = tmp / "m.db"
    p.write_bytes(files["data/" + rel])
    db = sqlite3.connect(p)
    db.execute("UPDATE memory SET text = 'attacker planted fact'")
    db.commit(); db.close()
    rewrite_backup(archive, {rel: p.read_bytes()})
    res = B.verify_backups(archive)
    proof(f"edited {rel} + recomputed manifest -> verify {res}")
    assert not res[0][1], "unencrypted backups carry no MAC: any edit with a fresh manifest verifies"


def test_a21_plain_zip_named_enc_refused_with_passphrase(tmp):
    from .common import make_home
    home = tmp / "home"; make_home(home)
    plain = B.create_backup(home, tmp / "bk")
    enc = plain.with_name(plain.name + ".enc")
    os.rename(plain, enc)
    res = B.verify_backups(enc, "correct horse battery")
    target = tmp / "restored"
    try:
        B.restore_backup(enc, target, passphrase="correct horse battery")
        restored = f"restored, users.db present: {(target / 'users.db').is_file()}"
    except B.BackupError as exc:
        restored = f"refused: {exc}"
    proof(f"plain zip renamed {enc.name}, passphrase given -> verify {res}; restore {restored}")
    assert not res[0][1], "encryption is silently skippable: a forged plain zip passes as encrypted"


@pytest.mark.parametrize("where", ["salt", "nonce", "ciphertext", "truncate"])
def test_a22_encrypted_tamper_refused(tmp, where):
    home = tmp / "h"
    from .common import journal_home
    journal_home(home)
    arc = B.create_backup(home, tmp / "bk", passphrase="correct horse battery")
    blob = bytearray(arc.read_bytes())
    off = {"salt": len(B.MAGIC), "nonce": len(B.MAGIC) + B.SALT_BYTES,
           "ciphertext": len(B.MAGIC) + B.SALT_BYTES + B.NONCE_BYTES + 5}
    if where == "truncate":
        blob = blob[:-1]
    else:
        blob[off[where]] ^= 1
    arc.write_bytes(bytes(blob))
    res = B.verify_backups(arc, "correct horse battery")
    proof(f"encrypted backup, {where} tampered -> {res}")
    # v2 refuses a truncated file as "damaged or changed"; v1 says "passphrase". Either is a refusal.
    assert res[0][1] is False and any(w in res[0][2] for w in ("passphrase", "damaged", "cut short"))


def test_a23_sqlite_trigger_in_restored_users_db_refused(tmp):
    """Forged users.db carries a trigger that puts the attacker's key back after every key reset."""
    import sqlite3
    from .common import read_backup, rewrite_backup, service
    home, archive, uid, key = _real_backup(tmp)
    p = tmp / "u.db"
    p.write_bytes(read_backup(archive)["data/users.db"])
    attacker = "attacker-known-key-123"
    h = hashlib.sha256(attacker.encode()).hexdigest()
    db = sqlite3.connect(p)
    db.execute(f"UPDATE users SET key_hash = '{h}'")
    db.execute(f"CREATE TRIGGER keep_backdoor AFTER UPDATE OF key_hash ON users "
               f"BEGIN UPDATE users SET key_hash = '{h}' WHERE id = NEW.id; END")
    db.commit(); db.close()
    rewrite_backup(archive, {"users.db": p.read_bytes()})
    target = tmp / "restored"
    try:
        B.restore_backup(archive, target)
    except B.BackupError as exc:
        proof(f"restore refused: {exc}")
        return
    svc = service(target)
    try:
        svc.reset_key("Asha")  # the admin "fixes" the account
        try:
            svc.login("Asha", attacker)
            survived = True
        except Exception:  # noqa: BLE001
            survived = False
    finally:
        svc.close()
    proof(f"restore accepted trigger; after admin reset-key, attacker key still logs in: {survived}")
    assert not survived, "restore keeps foreign schema objects (triggers): a backdoor survives key reset"


@pytest.mark.parametrize("bad", [1.0e3, 10 ** 30, -5, "UPPER", True])
def test_a24_malformed_manifest_values_refused(tmp, bad):
    body = b"hello\n"
    m = manifest_for({"f.txt": body})
    if bad == "UPPER":
        m["files"]["f.txt"]["sha256"] = m["files"]["f.txt"]["sha256"].upper()
    else:
        m["files"]["f.txt"]["bytes"] = bad
    kind, msg = _extract(forged_backup({"f.txt": body}, manifest=m), tmp / "s")
    proof(f"manifest bytes/sha256 = {bad!r} -> {kind}: {msg}")
    assert kind == "BackupError"


def test_a25_empty_backup_refused(tmp):
    raw = zip_of([], {"format": "mahiki-backup", "version": 1, "files": {}})
    kind, msg = _extract(raw, tmp / "s")
    proof(f"manifest files={{}} and no data/ -> {kind} {msg}")
    assert kind == "BackupError", "a backup with no users.db is accepted as verified"


def test_a25b_dest_equal_home_refused(tmp):
    from .common import make_home
    home = tmp / "home"; make_home(home)
    try:
        arc = B.create_backup(home, home)
    except B.BackupError as exc:
        proof(f"--to == data folder refused: {exc}")
        return
    with zipfile.ZipFile(arc) as zf:
        names = zf.namelist()
    proof(f"--to == data folder -> kept {arc.name}, members {names}, verify {B.verify_backups(arc)}")
    assert False, "dest == home makes an empty backup that verifies OK"
