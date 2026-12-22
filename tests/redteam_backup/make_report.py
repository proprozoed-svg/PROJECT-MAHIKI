"""Run the red-team suite and write docs/review/backup_break_report.md.

    python tests/redteam_backup/make_report.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# test function -> (plan attack, what it does, severity if it fails, smallest fix)
META = {
 "test_a01_zip_slip_names_refused": ("1", "Zip-slip names: ../, /etc, C:/, backslash", "Critical", "keep safe_rel check"),
 "test_a02_ntfs_stream_name_refused": ("2", "NTFS stream name data/x.db:evil", "Medium", "refuse ':' in names"),
 "test_a03_windows_reserved_names_refused": ("3", "CON, aux.json, nul, trailing dot/space", "Medium", "refuse reserved and trailing dot/space names"),
 "test_a04_case_collision_refused": ("4", "Case collision settings.json / Settings.json", "Low", "refuse names equal under casefold()"),
 "test_a05_unicode_nfc_nfd_collision_refused": ("5", "NFC vs NFD duplicate names", "Low", "refuse names equal under unicodedata.normalize('NFC').casefold()"),
 "test_a06_file_dir_collision_is_backup_error": ("6", "File/folder name collision", "Low", "check prefixes before writing"),
 "test_a07_dot_segment_duplicate_refused_before_write": ("7", "data/./x aliases data/x", "Medium", "refuse '.' segments"),
 "test_a08_symlink_member_refused": ("8", "Symlink zip member", "High", "keep mode-bit check"),
 "test_a09_symlink_in_data_folder_reported": ("9", "Symlinks inside the live data folder", "Medium", "print one line per skipped symlink in the backup output (perms.secure_tree already finds them)"),
 "test_a10_hardlink_to_outside_file_refused": ("10", "Hardlink to an outside file in the data folder", "Medium", "refuse or report st_nlink > 1 for non-.db files"),
 "test_a11_planted_partial_symlink_in_backup_folder": ("11", "Planted .partial symlink in backup folder", "High", "random name + O_EXCL|O_NOFOLLOW"),
 "test_a12_planted_partial_symlink_in_offsite_folder": ("12", "Planted .partial symlink in offsite folder", "High", "same as 11"),
 "test_a13_backup_folder_symlinked_into_home": ("13", "Backup folder is a symlink into the data folder", "Low", "resolve() check"),
 "test_a14_lying_header_bomb_stops_with_backup_error": ("14", "Zip bomb with a lying size header", "Medium", "catch zipfile.BadZipFile, zlib.error, EOFError around every member read and raise BackupError"),
 "test_a14b_honest_bomb_stops_at_limit": ("14", "Zip bomb, honest header", "High", "declared-size check"),
 "test_a15_many_empty_members_refused_before_writing": ("15", "20,000 empty members", "Medium", "MAX_MEMBERS before writing"),
 "test_a16_deep_nesting_refused": ("16", "5,000-level nested path", "Low", "refuse names over 255 bytes per part / 1024 total, and depth > 32; or catch OSError in _extract"),
 "test_a17_peak_ram_vs_data_size": ("17", "Peak RAM of backup/restore vs data size (4 GB box)", "Medium", "stream: write zip to the .partial on disk, encrypt in chunks (or say 'encrypted backups need ~3x data in RAM' and refuse above RAM/3)"),
 "test_a18_data_over_limit_message_names_limit": ("18", "Data folder over the 2 GiB limit", "Low", "check size before the snapshot"),
 "test_a19_export_reads_everything_before_size_check": ("19", "Export reads all data before the size cap", "Medium", "sum lengths with SQL (SUM(LENGTH(text))) and file sizes before reading; add a per-user rate limit"),
 "test_a20_byte_change_with_recomputed_manifest_refused": ("20", "Edit users/memory db + recompute manifest (unencrypted)", "High", "HMAC the manifest with a key kept outside the backup folder (e.g. in the data folder), or make encryption mandatory for off-box copies"),
 "test_a21_plain_zip_named_enc_refused_with_passphrase": ("21", "Plain zip renamed .zip.enc", "Critical", "refuse by name (done); see n13"),
 "test_a22_encrypted_tamper_refused": ("22", "Encrypted backup: salt/nonce/ciphertext/truncate", "High", "AES-GCM tag (works)"),
 "test_a23_sqlite_trigger_in_restored_users_db_refused": ("23", "Forged users.db with a trigger that survives reset-key", "High", "after extract, refuse any .db whose sqlite_master has triggers/views not in the expected schema"),
 "test_a24_malformed_manifest_values_refused": ("24", "Manifest bytes float/huge/negative/uppercase/bool", "Low", "type checks (work)"),
 "test_a25_empty_backup_refused": ("25", "Empty manifest", "High", "refuse empty files (done)"),
 "test_a25b_dest_equal_home_refused": ("25", "--to equal to the data folder", "High", "refuse dest inside home (done)"),
 "test_a26_truncated_journal_refused": ("26", "Truncated auth.jsonl at backup time", "Critical", "check against live head (done); see n11"),
 "test_a27_missing_head_reported": ("27", "Live .head deleted", "Medium", "when a journal with >0 lines has no .head, refuse (or print a loud warning) instead of writing a fresh head"),
 "test_a28_audit_jsonl_does_not_break_backup": ("28", "Real gateway audit.jsonl", "Critical", "only JOURNALS get a head (done)"),
 "test_a29_half_line_cut_and_chain_continues": ("29", "Half-written journal line, restore, chain continues", "Medium", "cut at last newline (works)"),
 "test_a30_non_utf8_journal_is_backup_error": ("30", "Non-UTF-8 byte in a journal", "Medium", "BackupError (done)"),
 "test_a31_restore_while_server_runs_refused": ("31", "Restore while `serve` is running", "High", "serve holds an fcntl/msvcrt lock on home/.lock; restore takes it non-blocking and refuses if held"),
 "test_a33_crash_between_renames_then_serve": ("33", "Crash between the two renames, then start", "High", "write home.restore-pending marker before the first rename; Service refuses to start when home is missing and a *.replaced-*/marker exists"),
 "test_a34_restore_into_nonempty_without_overwrite": ("34", "Restore into a non-empty folder, no --overwrite", "Medium", "works"),
 "test_a35_old_backup_reverts_key_reset_silently": ("35", "Restore of a pre-reset backup revives a leaked key", "Medium", "compare users.db session_gen/key_hash with the live one and list reverted users; require --i-understand"),
 "test_a36_restored_tree_modes": ("36", "Restored tree modes under umask 022", "High", "_secure_tree (done)"),
 "test_n03_restore_staging_left_world_readable_on_crash": ("36", "kill -9 mid-restore: staging modes", "High", "0600 at create (done)"),
 "test_a37_backup_under_concurrent_chats": ("37", "3 backups while 10 threads chat; restore + login", "High", "works"),
 "test_a37b_user_folder_vanishes_mid_backup": ("37", "User folder removed while the backup walks it", "Medium", "wrap each file copy: catch FileNotFoundError and sqlite3.Error -> BackupError naming the file"),
 "test_a38_disk_full_backup_folder": ("38", "Disk full in the backup folder (1 MiB tmpfs)", "Medium", "try/except around _write_private: unlink the partial, raise BackupError"),
 "test_a38b_disk_full_offsite": ("38", "Disk full in the offsite folder", "Medium", "catch OSError in copy_offsite, raise BackupError (cleanup already works)"),
 "test_a38c_disk_full_restore": ("38", "Disk full during restore", "Medium", "catch OSError in restore_backup/_extract, raise BackupError (cleanup works)"),
 "test_a38d_disk_full_staging_tmp": ("38", "Disk full in TMPDIR (staging)", "Medium", "catch OSError around the snapshot; stage next to dest instead of /tmp"),
 "test_a39_cross_user_export": ("39", "Cross-user export tricks over HTTP", "Critical", "works"),
 "test_a39b_stolen_token_exports_everything_without_key": ("39", "Stolen token = one-request full dump", "Medium", "require the key again (POST /export with key) or a token younger than N minutes"),
 "test_a39c_export_no_rate_limit": ("39", "Export has no rate limit", "Low", "one export per user per minute (429)"),
 "test_a40a_retention_with_future_named_junk": ("40a", "Junk named for year 2999 + --keep", "High", "ignore future names (done)"),
 "test_a40b_clock_set_back_deletes_new_backup": ("40b", "Clock set back a day + --keep 1", "High", "never delete the file just written; sort by created_utc in manifest or mtime, and keep `final` always"),
 "test_a40c_backup_and_export_file_modes": ("40c", "Backup / export file modes under umask 022", "High", "0600 (done)"),
 "test_a40d_offsite_empty_mountpoint_refused": ("40d", "Offsite = empty, unmounted mountpoint", "Medium", "refuse when offsite st_dev == backup folder st_dev (or os.path.ismount is False) unless --offsite-same-disk"),
 "test_a40e_cron_line_passes_mahiki_home": ("40e", "cron line ignores MAHIKI_HOME", "Medium", "prefix the cron command with MAHIKI_HOME=<quoted>"),
 "test_a40e2_schtasks_ampersand_injection": ("40e", "schtasks: & in MAHIKI_HOME runs a 2nd command", "Medium", "write set \"MAHIKI_HOME=...\" with quotes, or refuse & | < > ^ % in paths"),
 "test_a40e3_cron_percent_in_path": ("40e", "cron: % in --to path", "Low", "escape % as \\% in render_cron"),
 "test_a40f_weak_passphrase_and_kdf": ("40f", "12345678 passphrase, scrypt N=2^15 not in header, env var not warned", "Low", "store N/r/p in the header (v2), raise N to 2^17, warn on weak passphrase, document /proc/<pid>/environ exposure"),
 "test_n01_corrupt_deflate_stream_is_backup_error": ("new", "One flipped byte in compressed data (bit rot)", "Medium", "catch BadZipFile/zlib.error/EOFError in _extract -> BackupError"),
 "test_n02_verify_folder_survives_one_bad_file": ("new", "`backup verify FOLDER` with one bit-rotted file", "Medium", "same as n01; verify_backups then reports each file"),
 "test_n04_user_file_named_jsonl_breaks_everyones_backup": ("new", "User sandbox file notes.jsonl", "Critical", "only JOURNALS get a head (done)"),
 "test_n05_user_file_named_db_breaks_everyones_backup": ("new", "User sandbox file phone.db that is not SQLite: every backup fails", "High", "use the SQLite API only for the known databases (users.db, background.db, users/*/{memory,conversations,tasks}.db); copy other files as bytes"),
 "test_n06_user_files_silently_dropped_by_suffix": ("new", "User files *.tmp, *.head, *.partial, *-journal, *-wal skipped", "Medium", "apply SKIP_SUFFIXES only next to a known .db/.jsonl, never in sandbox/ or skills/"),
 "test_n07_db_locked_exclusively_during_backup": ("new", "A .db held EXCLUSIVE: backup hangs forever", "Medium", "sqlite3.connect(timeout=...) plus backup(pages=..., sleep=...) with a deadline -> BackupError"),
 "test_n08_dest_is_a_file": ("new", "--to names an existing file", "Low", "catch FileExistsError/NotADirectoryError -> BackupError"),
 "test_n09_offsite_inside_data_folder": ("new", "--offsite inside the data folder: next backup nests the old one", "Low", "apply the dest-inside-home check to --offsite too"),
 "test_n10_restore_check_dry_run_writes_outside": ("new", "`restore --check` writes nothing", "Medium", "works"),
 "test_n11_truncate_and_delete_head_is_laundered": ("new", "Truncate auth.jsonl AND delete its .head", "High", "a journal with lines but no head is refused (same fix as 27)"),
 "test_n11b_truncate_and_rewrite_head": ("new", "Truncate auth.jsonl and recompute the unkeyed head", "Medium", "HMAC the head with a server key, or anchor the last head in each backup and refuse a seq lower than the newest kept backup's"),
 "test_n12_retention_junk_dated_tomorrow": ("new", "3 empty zips dated +23 h push out the real backup", "High", "count only files that pass verify (or carry a manifest), and never delete the file just written"),
 "test_n13_plain_zip_accepted_when_passphrase_given": ("new", "Plain .zip accepted although a passphrase was given", "Medium", "if a passphrase is given, require MAGIC regardless of the name"),
 "test_n14_partial_left_after_disk_full": ("new", "Hidden .partial left after disk full", "Medium", "unlink partial in an except around _write_private"),
 "test_n15_symlinked_journal_head_read": ("new", "FIFO in place of .head", "Low", "works (FIFO treated as no head; see n11)"),
}
SEV = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}


def esc(s):
    return s.replace("|", "\\|").replace("\n", " ")


def main():
    with tempfile.TemporaryDirectory() as t:
        out = Path(t) / "r.json"
        env = {**os.environ, "RT_RESULTS": str(out)}
        run = subprocess.run([sys.executable, "-m", "pytest", "tests/redteam_backup", "-q", "-p", "no:cacheprovider"],
                             cwd=REPO, env=env, capture_output=True, text=True)
        results = json.loads(out.read_text())
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    rows = {}
    for nodeid, r in results.items():
        file, test = nodeid.split("::")
        base = test.split("[")[0]
        row = rows.setdefault(base, {"file": file, "outcome": "passed", "proof": [], "msg": []})
        if r["outcome"] == "failed":
            row["outcome"] = "failed"
        elif r["outcome"] == "skipped" and row["outcome"] == "passed":
            row["outcome"] = "skipped"
        row["proof"] += r["proof"] or ([r["message"][:200]] if r["message"] else [])
    lines = []
    fails = sorted((k for k, v in rows.items() if v["outcome"] == "failed"), key=lambda k: (SEV[META[k][2]], k))
    passes = [k for k, v in rows.items() if v["outcome"] != "failed"]
    for title, keys in (("FAIL", fails), ("PASS / SKIP", passes)):
        lines.append(f"\n### {title} ({len(keys)})\n")
        lines.append("| # | Plan | Attack | Result | Severity | Proof (command, then output) | Smallest fix |")
        lines.append("|---|---|---|---|---|---|---|")
        for i, k in enumerate(keys, 1):
            plan, what, sev, fix = META[k]
            row = rows[k]
            proof = " / ".join(dict.fromkeys(p.replace(str(Path(tempfile.gettempdir())), "/tmp") for p in row["proof"]))
            if len(proof) > 420:
                proof = proof[:417] + "..."
            res = {"failed": "**FAIL**", "passed": "PASS", "skipped": "SKIP"}[row["outcome"]]
            cmd = f"`pytest {row['file']}::{k}`"
            lines.append(f"| {i} | {plan} | {esc(what)} | {res} | {sev if row['outcome'] == 'failed' else '-'} | "
                         f"{cmd}<br>{esc(proof)} | {esc(fix)} |")
    table = "\n".join(lines)
    target = REPO / "docs" / "review" / "backup_break_report.table.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"<!-- generated by tests/redteam_backup/make_report.py against {head} -->\n"
                      f"Suite run: {run.stdout.strip().splitlines()[-1] if run.stdout.strip() else run.stderr[-200:]}\n"
                      + table + "\n")
    print(target, f"{len(fails)} FAIL / {len(passes)} PASS", file=sys.stderr)


if __name__ == "__main__":
    main()
