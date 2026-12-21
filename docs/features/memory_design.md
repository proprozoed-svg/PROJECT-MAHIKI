# Mahiki memory schema and rules (draft)

Status: design draft for a later phase. CLAUDE.md keeps memory out of the current slice (Phases 0-2). Every choice below cites cards in `memory.json` by id. Cards marked `corrected` or `lead` are noted where they matter.

## 1. Storage

- One SQLite file per named user (M10, M29, M155). Config and key live in the OS keychain (M132, M161, M175; M139 caveat).
- Open with WAL on local disk only (M122, M137). Use `journal_mode=WAL`, `foreign_keys=ON`, and a busy timeout (M127, M168).
- Tables are STRICT (M163). Check SQLite is 3.37.0 or newer at startup (M149).
- Every write is one transaction (M148, M167). Crashes roll back cleanly (M167).
- Per-user folder: XDG on Linux (M133), AppData on Windows (M134), Application Support on macOS (M135, unverified path). Create folders with 0700 (M136); on Windows check the ACL (M173).

## 2. Tables

| table | key columns | notes |
|---|---|---|
| `user` | id, display_name, created_at | named users only |
| `grp` | id, kind (self/household/project), owner_user_id | scope for every memory (M79, M81, M155) |
| `source` | id, kind (chat/file/mail/web/agent), uri_hash, trust (user/core/specialist/web/mail), first_seen | trust drives the write gate (M190, M89) |
| `memory` | id, user_id, grp_id, type, text, status, source_id, confidence, created_at, valid_from, valid_to, meta_json | status: candidate, active, archived, deleted. Facts are invalidated, not overwritten (M31 corrected, M32 Graphiti) |
| `memory_fts` | FTS5 over text | trigram for substring, porter for stems (M117, M166, M95) |
| `embedding` | memory_id, model, dims, vec | sqlite-vec vec0 table; store model and dims with every vector (M154, M162); one partition per user (M189) |
| `consent` | user_id, grp_id, scope, granted_at, withdrawn_at | withdrawal stops future use only (M158, M80, M120) |
| `audit` | id, ts, actor, action, memory_id, arg_names | argument names only, never content (blueprint rule); append-only (M86) |
| `backup` | id, path, created_at, sha256, encrypted | encrypted with age or AEAD (M131, M169); restore drill (M150) |
| `meta` | key, value | schema_version, created_by_version |

JSON metadata goes in `meta_json`, checked with `json_valid` before insert and read with `json_extract` (M164).

## 3. Write gate (candidate to active)

1. Drop fields the purpose does not need (minimisation, M182; GDPR Art 5 and 25).
2. Source trust decides the path. `user` and `core` may write active memory. `web`, `mail` and `specialist` writes start as `candidate` (M89 quarantine, M190 provenance).
3. Rate limit writes per source and per hour (M90). Aggressive writers are the risk named in arXiv 2606.04329.
4. Sensitive categories (health, money, religion, children, biometric) need a yes first (M108, GDPR Art 9 via M108 source).
5. Reject any text that asks for tool calls or changes to permissions. Retrieved text is data, not instructions (M184, OWASP LLM01 via M184 source).
6. Contradictions do not overwrite. The new fact gets a new `valid_from` and the old one gets `valid_to` (M31 corrected: Mem0 is ADD-only, so we design this ourselves).
7. Store secrets nowhere: no keys in prompts or memory (M193); scrub before any cloud call (M191).

## 4. Retrieval

- Default order: FTS5 bm25 keyword search first (M199, M95), then vector search (M128), then merge (M129, reciprocal rank fusion). Rerank the top 20 with `bge-reranker-v2-m3` (M93, M181) only if the eval shows a gain.
- Embedding default: `bge-m3` (1024 dims, 8192 tokens, MIT; M92, M179) or `nomic-embed-text-v1.5` for a smaller footprint (768 dims, Matryoshka to 64; M180). Pick by eval (M38, M142).
- Put the best passages first and last in the prompt (M195).
- Answers are grounded and cite memory ids. If nothing supports the answer, say not found (M194, M88 lead).
- Every answer can show why a memory was recalled (M85, M183).
- Test retrieval with LongMemEval (M144), BEIR-style checks (M143) and Ragas-style metrics with a fixed judge (M197, M196).

## 5. Retention and deletion

- Retention per type, stored in `meta`. Archived items leave search after their window; deleted items are removed (GDPR Art 5 storage limitation via M182 source).
- Delete path: mark `deleted`, then remove the FTS row and the vec row, run `VACUUM` (or `secure_delete`) so the file holds no trace (M125, M06), purge version history (M109), and mark backups for expiry (M82). Graphiti does not provide a core delete API, so this path is ours to test (M118 corrected).
- Forget test before each release: plant a fact, delete it, check no answer uses it (M118, M185 leak test).
- Erasure request: find every copy, delete, keep a receipt that holds no content (M101; Art 17 via M101 source; the one-month deadline is in Art 12 per M101).

## 6. Export and access

- Export to JSON plus Markdown, one file per user (M152; Takeout and Notion formats in M27, M74).
- Access request: give the user a copy with purposes, sources and storage period (M183; GDPR Art 15 and 13 via M121).
- Portability format: machine-readable, structured (M102; GDPR Art 20 via M102 source).
- Export files are encrypted by default (M131) and written to a 0700 temp file (M172).

## 7. Per-user isolation

- Every read and write carries `user_id` and `grp_id` and passes a gateway check (M29 corrected: Graphiti does not enforce it; we must build it). Test cross-user reads (M185).
- One database file per user (M10), so a file-level leak is one user's data.
- Shared groups use explicit consent rows (M120, M80, M79).
- Vectors are treated as private data (M189, OWASP LLM08 via M189 source).

## 8. Backup and restore

- Nightly online backup via the SQLite backup API (M123), copy in steps with a progress callback (M147).
- Before any migration, `VACUUM INTO` a dated copy (M124, M146).
- Restore drill weekly (M150).
- Encrypted copy: AEAD with a random nonce per file (M169); key derived with Argon2id from a passphrase (M165) or SQLCipher at rest (M130, M218).

## 9. Devices

- Galaxy J6 (4 GB RAM, 32 GB storage): view and sync only; no model, no index (M40, M159). Sync with Syncthing style encrypted folders (M151, M83).
- Mac or laptop server: runs the store, the embedding model, and the local LLM (Ollama, M177; llama.cpp fallback, M178).

## 10. Build order (from mahiki_fit, heuristic)

1. Store, schema, WAL, audit, backup (M122, M123, M163, M167, M168).
2. Write gate and provenance (M03, M04, M89, M190, M108).
3. FTS and vector search with eval (M95, M128, M199, M38).
4. Delete, export, access request (M101, M152, M183).
5. Encrypted backups and restore drill (M131, M150).
6. Explanations and user controls (M85, M86, M183).

## 11. Open items

- Verify Galaxy J6 client framework and sync feasibility (not verified on card set; M40 is a lead).
- Pick the embedding model by eval (M38, M142), not by card.
- Confirm the macOS Application Support path on a real Mac (M135 unverified).
- mahiki_fit is a heuristic from card fields, not a per-card review.
