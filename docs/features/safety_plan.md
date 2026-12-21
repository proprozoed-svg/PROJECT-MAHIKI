# Mahiki safety build plan

Built from the 14 gaps in `safety.json` (`mahiki_gap_list`). Each step names the smallest change, the test that proves it, and the cards that back it. Order is by risk first, then by cost.

Ground rules (from CLAUDE.md and the README): standard library only, no generated code is ever executed, log argument names and never values, deny by default.

## Order

| # | Gap | Severity | Smallest next step | Test that proves it | Backed by |
|---|-----|----------|--------------------|---------------------|-----------|
| 1 | G-01 Kill switch only on PR #14 | high | Land PR #14 after owner review. Kill check already in place. | `test_kill_switch_cancels_running_task`; `test_kill_on_blocks_new_tasks`; `test_kill_off_does_not_revive_cancelled` | S-001, S-195 |
| 2 | G-02 No backup of data folder | high | Nightly restic backup of `MAHIKI_HOME` to an external path, plus a monthly `restic check --read-data-subset`. Script, not app code. | Restore a backup into a temp folder and diff it against the source. Fails if any file differs. | S-090, S-091, S-206 |
| 3 | G-03 No OS-level sandbox | high | On Linux only: run evaluator checks under bubblewrap with no network and only the sandbox folder bound. Fall back to the current subprocess path with a warning elsewhere. | `test_check_cannot_read_outside_sandbox` (plant a file outside, expect failure); `test_check_has_no_network` | S-008, S-007, S-134 |
| 4 | G-04 No egress host allow-list | high | One HTTP wrapper with a host list in config. Refuse and log any other host. | `test_unlisted_host_refused`; `test_refusal_logged_without_body` | S-055, S-187 |
| 5 | G-05 Skills load with no hash check or scan | high | SHA-256 manifest per skill file, checked at load. AST scan (no execution) that flags exec, network and delete calls. | `test_modified_skill_refused`; `test_scan_flags_exec_without_running_code` | S-058, S-060, S-121 |
| 6 | G-13 Secret scrub not on outbound sends | medium | Run the existing `redact()` on every outbound message before the gateway sends it. | `test_outbound_key_masked`; `test_password_pair_masked` | S-053, S-158, S-051 |
| 7 | G-07 No per-tool rate limit | medium | Token bucket per tool name in `gateway.py`. Start with 5 tier-3 requests per day. | `test_bucket_refills_at_rate`; `test_burst_capped_at_size`; `test_tier3_daily_cap` | S-065, S-066 (token bucket source on S-065) |
| 8 | G-08 No spend cap for remote calls | medium | Per-day spend counter kept in the journal. Refuse remote calls over the cap. | `test_remote_call_refused_over_cap`; `test_local_call_not_counted` | S-067, S-037 |
| 9 | G-06 Journal not signed | medium | Sign the head hash each day with a key kept in the OS keychain. | `test_tampered_line_detected`; `test_signature_mismatch_fails_verify` | S-064, S-063, S-021 |
| 10 | G-12 Outbound calls not logged | medium | Log host and byte count per remote call. Never content. | `test_log_has_host_and_size_not_content` | S-115, S-160, S-170 |
| 11 | G-10 Memory write gate on another branch | medium | Review `claude/memory-write-gate`, merge when owner says so. | Existing tests on that branch pass; add `test_untrusted_source_held_until_confirmed` | S-103 |
| 12 | G-09 No data export | medium | `python -m mahiki export` writes memory, tasks and settings to one JSON file, encrypted with a passphrase. | `test_export_roundtrip`; `test_export_without_passphrase_refused` | S-073, S-183, S-026 |
| 13 | G-11 Deletion leaves no tombstone | low | Write a hash-only deletion record. Say in the reply that backups keep the item until they expire. | `test_tombstone_has_hash_not_content` | S-074, S-202 |
| 14 | G-14 No second approver | low | Design only. Build after a second profile exists. | None yet; write the design first | S-107, S-179 |

## Notes

- Steps 1 to 5 close the high-severity items. Do them before any new feature that touches files, network or skills.
- Step 2 is a script run by the owner's machine, not a feature in the app. It needs no new dependency.
- Step 3 is Linux only. The Mac server and the Galaxy J6 client fall back to the subprocess path; state that in the README NOT_BUILT list.
- Step 9 needs a crypto library. Standard library has `hmac` and `hashlib`, but signing needs a new dependency, which CLAUDE.md says must be justified in ARCHITECTURE.md. Use `hmac` with a keychain-held key as the first version.

## Cards that back this plan

See `mahiki_fit` on each card for where it runs: Galaxy J6 client, Mac or home server, or both.

## Still open after this plan

- Phone-side safety (Galaxy J6): stop from notification (S-099), Android Keystore for the vault key (S-173), biometric unlock (S-174, S-175). Not on this list because the client is not built yet.
- Evals (HarmBench, AgentDojo and others): not yet opened; see the safety.json cards once they are added.
