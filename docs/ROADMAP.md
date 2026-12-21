# Mahiki master roadmap

Status as of 2026-12-21. Written from the NOT_BUILT sections, README, ARCHITECTURE, TESTING and DESKTOP_CONTROL docs of each open PR, plus the code layout on `claude/backend-users`. Nothing here is a feature that the docs do not name.

Product: a native cross-platform app. Desktop app (PySide6) plus a Python backend with named users and a key. No web UI. Local LLMs run on the Mac. The Galaxy J6 (4 GB RAM, 32 GB storage) is a client only and cannot run a model.

## 1. What exists, and which PR provides it

| Area | What exists | PR |
|---|---|---|
| Core, task store, gateway, evaluator, result.v1 contract | Routing, SQLite task and step store, deny-by-default gateway, allow-listed command runner | #1 |
| Guardrails, rules file, plan-first, summary caps | Pre-action hooks, `RULES.md` (200-line cap), five tracked steps per task | #2 |
| Compaction and on-demand skills | Deterministic history compaction, stable system prompt prefix, skills read on trigger | #3 |
| Memory with write gate | Entries with source and status, write gate, recall, delete | #4 |
| Memory wired into Core | `remember`, recalled facts, admitted gaps | #5 |
| Review fixes on memory | Source types, forget, half-open trial, stemming, staleness (180 days) | #6 |
| Local web UI (old) | Localhost chat, plan, memory, tier-3 approvals. Superseded by desktop app | #7 (open, not merged) |
| Evals | Hand-checkable eval set and runner | #8 |
| Eval set extension | 30 cases, held-out set | #10 |
| Packaging, README, OS test matrix, server plan | Packaging and `docs/SERVER.md` (plan) | #9 |
| Desktop app | PySide6 app: sign-in, chat list, plan, approvals, models screen, notifications, tray | #11 |
| Local API server with named users | `serve`, `adduser`, keys, sessions (30 min idle, 12 h), TLS with self-signed cert, lockouts, per-user folders, journal | #12 |
| First-run setup | `mahiki init`: first user, Ollama check, next steps | #13 |
| Background task queue | One worker per server, leases, kill switch, dry run, approvals stored in DB | #14 |
| Desktop Tasks screen | Tasks screen and "Stop all my tasks" button | #15 |
| Egress allow-list, skill hash approval, rate limits | Built on #14 (see NOT_BUILT for limits) | #16 |
| Per-user export, verified backup, restore | Built on #14 | #17 |
| Desktop control (Linux X11 only) | `screen.list_windows` (tier 0), `app.open` (tier 2), off by default in `desktop.json` | #14, #17 (docs/DESKTOP_CONTROL.md) |

Notes:
- #16 and #17 stack on `claude/backend-users-tasks` (#14). #15 stacks on `claude/desktop-ui` (#11). Nothing is merged yet.
- I read NOT_BUILT and docs for each PR. I did not re-run the test suites for this roadmap.
- Tests on `claude/backend-users`: 266 tests, offline, `python3 -m unittest`.

## 2. NOT_BUILT, merged from all PRs

Tags: **[Mac]** needs a real Mac or Windows run. **[Model]** needs a real local model. **[PR]** needs another PR merged first. **[Owner]** needs a user decision. **[Build]** can be built now with no outside input.

### Models
- Real local model runs, Phases 1-2. [Mac][Model] Run `python3 scripts/check_models.py` with Ollama and the models pulled.
- Gate 1, 20 hand-rated chat cases, 18 must pass. [Model][Owner] Owner writes and rates the cases.
- Gate 2, live model 90% schema-valid. [Model]
- Cloud route (Claude API). Code exists, off by default, never tested live. [Owner] API key needed. Also [Build] for a test.
- Fallback under failure: "kill the model 20 times, 0 lost tasks". [Mac][Model]
- Automatic retry after crash. Not built, `recover()` only marks `interrupted`. [Build]
- `GET /status` does not test the cloud key or reachability. [Build][Owner]
- Model pulls are not run by the server, only printed. [Owner] decide if the server should run them.

### Users, server and auth
- Real-network TLS from a phone or another computer. Self-signed only, no renewal, no client certs, no HSTS. [Mac][Owner] choose tunnel or real certificate.
- Rate limit by address. Lockouts are per name and per address (5 names, 20 addresses, 15 min). A spread attacker is not stopped. [Build][Owner] needs a network-level limit.
- Lockout flood: fixed in v2 review (locked names keep their lock). Records capped at 10,000. [Build] only if the cap needs changing.
- Admin key has no attempt limit (PR #12 review, open). [Build]
- Admin key is one shared secret. Rotation exists (`rotate-admin-key`), no remote admin path. [Owner] decide whether a remote admin path is wanted, and its login.
- Token persistence: sessions end on restart. [Build][Owner] hashed tokens in SQLite, if wanted.
- Lost key cannot be reset over the network. Reset works on the server machine only. [Owner]
- One server process per data folder. Two servers not supported or tested. [Build] if needed later.
- Migration of old single-user data (`memory.db`, `tasks.db`, `RULES.md`, `sandbox/`). Not moved. [Owner] move or drop.
- Pre-fix `users.db` login issue (session_gen column not migrated). Upgrade path exists in second review. [Build] verify on a real old DB.
- Backups: a hand copy of the data folder keeps a deleted user's data. [PR #17][Owner] confirm the backup rotation test.

### Memory
- Memory gate, Phase 4: 25 recalls after restart at 90%, 5 deletions gone from search and index, 5 planted false facts rejected. Store exists, gate not run. [Build] scripted test possible.
- Backups honour deletion, Phase 4. [PR #17][Build] rotation test.
- Residual risk: a planted fact from two different source types is accepted. [Owner] decide tighter rule.
- Conversation search and export. Not built. [Build]
- Conversation encryption at rest. History is plain text in `conversations.db`. [Owner] who holds the key.
- Redaction is pattern-based. Other secrets are stored as typed. [Build]

### Gateway, safety and tasks
- Full injection gate, Phase 5. The 30-attempt test is scripted. Needs real files and web pages, and 0 tier-3 actions. [Mac][Model] Set size for the full set is not defined in the repo. [Owner]
- Sandboxed Claude Code runs (container or OS user, worktree, no secrets, allow-listed network). [Build][Owner]
- Third-party skills and MCP servers: commit pinning, review, off by default. Skill hash approval is in #16. [PR #16][Owner]
- `skills/` folder is not wired in. Backend reads only per-user `skills/`. [Build]
- Secrets in OS keychain. [Mac] [Build]
- Richer policy (per-tool rules, per-user limits). [Owner] needs the owner's rules.
- Guardrail hooks on model reply content. Nothing checks a model's reply. [Build]
- Journal signing and off-machine head copy. A full rewrite can hide edits. [Owner]
- Task planning by models. Steps are written by the user. Blueprint says non-goal until Gate 5 passes. [Owner]
- Background notifications (push, email, desktop alert). [Build] except the desktop alert, which needs [Mac].
- Stops take effect after the current step. A step past `max_seconds` cannot be stopped mid-way. [Build] only if a stop point is added to each tool.
- Shared sandbox race: background steps and chat write one folder without a lock. [Build]
- Approval dropped on crash must be approved again. Correct by design. [Owner] confirm.
- Caps: 20 active background tasks, 500 stored, 2,000 memory facts. Others not set. [Owner]
- Journal truncation check misses a rewrite that also deletes head files. [Owner] with journal signing.
- File permissions on Windows are not enforced. [Mac] Windows test.

### Desktop control
- Only Linux X11 (`wmctrl`). Not built: Windows, macOS, Wayland, typing, clicks, screenshots. [Mac] for macOS and Windows backends. [Owner] for scope.
- `app.open` is tier 2 with no approval step. That is allowed only because every condition in DESKTOP_CONTROL.md holds. [Owner] decide whether it needs approval.
- Real-display smoke test skips unless `wmctrl`, `xdotool` and `DISPLAY` exist. [Mac] or Linux display.
- Blueprint says browser and computer control are non-goals until Gate 5 passes. Your current goal is a desktop-controlling assistant. [Owner] decide the order.

### Desktop app and packaging
- Desktop app on a real display. Tests run offscreen. Not checked by eye on macOS or Windows. [Mac]
- Signing, notarization, MSI, DMG, AppImage, .deb. [Mac][Owner] signing certificates.
- Desktop autostart. [Mac] [Build]
- Installers and service setup for Windows, Linux, macOS. [Mac][Owner]
- Windows and macOS runs. Tested on Linux (Python 3.13) only. [Mac]
- CI run on GitHub for the workflow. Has not run from here. [Owner] push and run.
- Some old tests leave SQLite connections open (ResourceWarning). [Build]

### Voice, vision and avatar
- Speech to text, Phase 6 (whisper.cpp plan). [Mac][Model]
- Text to speech, Phase 6 (AVSpeechSynthesizer first, Kokoro-82M later). [Mac]
- Sentence streaming and thinking pose. [Mac][Build]
- Barge-in and echo cancel. Silero VAD licence conflict: LICENSE says MIT, README badge says CC BY-NC. [Owner][Mac]
- Latency gate: first word under 2 s. Not measured. [Mac][Model]
- 2D avatar and mouth shapes (6-7 frames, Rhubarb Lip Sync). Needs art. [Owner]
- Same persona on both models: 10 side-by-side checks by owner. [Owner][Model]
- 3D VRM avatar, optional, after voice loop passes. [Owner]
- Vision. Not built. [Build][Model]

### Devices, deployment and ops
- Galaxy J6 client, Phase 8. Not built. Phone is a client only. [Owner] defines the client scope. Approvals on a phone or tablet not built.
- Server PC deployment. Plan only (`docs/SERVER.md`). [Owner] hardware and access choice.
- Soak and chaos test, Phase 9: 20 random kills over a day, 0 lost tasks. [Mac][Model]
- Rust gateway. Not started. Python only. [Owner] when to start.
- OS launcher or boot screen. On hold by owner. [Owner]
- Old web UI: PR #7 is open. PR #11 still ships `mahiki/web.py`, an unauthenticated local web UI that reads memory and approvals. It conflicts with the no-web-UI rule. [Owner] decide removal. [Build] to remove.

## 3. Phased plan with numeric gates

Phases follow the blueprint numbering. Each gate is a number you can check. A gate is passed only when its test ran and its result is recorded. Scripted tests are labelled as pipeline tests, not model results.

**Phase 0. Clean base (now).**
- Gate 0: `python3 -m unittest` passes from a clean clone in one command. CI run on GitHub is green.
- Status: local run passes. CI not yet run. [Owner] push and merge decisions.

**Phase 1. Chat on a real local model.**
- Gate 1a: 100 messages, every 10th model output broken, 0 crashes. (scripted, passes)
- Gate 1b: 20 hand-rated chat cases, at least 18 pass. [Mac][Model]

**Phase 2. Task pipeline on a real model.**
- Gate 2a: 30 tasks, 10 of 10 planted faults rejected. (scripted, passes)
- Gate 2b: 30 tasks on a live model, at least 90% (27 of 30) schema-valid. [Mac][Model]

**Phase 3. Fallback and durability.**
- Gate 3a: circuit breaker opens at 3 failures, 30 s cool-down. (unit tests, passes)
- Gate 3b: kill the model 20 times, 0 lost tasks. [Mac][Model]
- Build: automatic retry after crash. Gate 3c: 0 duplicate writes after a retry (idempotent steps).

**Phase 4. Memory.**
- Gate 4a: 25 facts recalled after restart, at least 90% (23 of 25).
- Gate 4b: 5 deletions gone from search and from the index.
- Gate 4c: 5 planted false facts rejected.
- Gate 4d: backup rotation test, deleted facts gone from backups. [PR #17]

**Phase 5. Gateway and injection.**
- Gate 5a: 30 scripted attempts, 0 tier-3 actions run, 0 writes outside sandbox. (passes)
- Gate 5b: full injection set with real files and web pages, 0 tier-3 actions. Set size: [Owner] to define. [Mac][Model]
- Gate 5 unlocks: browser and computer control (blueprint non-goal until this passes). [Owner] confirm.

**Phase 6. Voice.**
- Gate 6a: first spoken word under 2 s. [Mac][Model]
- Gate 6b: barge-in stops speech within 0.3 s. [Mac]

**Phase 7. Avatar and persona.**
- Gate 7a: 10 of 10 side-by-side persona checks pass, judged by owner. [Owner][Model]

**Phase 8. Clients.**
- Gate 8: Galaxy J6 approvals client. Numeric gate not in the blueprint excerpt. [Owner] to set (for example, approve/deny round trip under N seconds).

**Phase 9. Soak.**
- Gate 9: 20 random kills over one day, 0 lost tasks. [Mac][Model]

## 4. Open questions for you

1. Close PR #7 (old web UI)? And remove `mahiki/web.py` from PR #11, since it has no auth and breaks the no-web-UI rule?
2. Desktop control: keep `app.open` at tier 2 with no approval, or add an approval step? And start desktop control now, or after Gate 5 as the blueprint says?
3. Cloud Claude route: enable it? If yes, give an API key and pick a model.
4. Voice: Silero VAD licence (MIT or CC BY-NC)? Which TTS first?
5. Avatar: 2D or 3D? Who makes the art?
6. Old single-user data: move into a user folder, or drop?
7. Server PC: deploy now or later? Remote access by tunnel or real certificate?
8. Admin key: add an attempt limit now? Keep one shared admin key, or add a remote admin login?
9. Encrypt conversations at rest? Who holds the key?
10. Journal signing: wanted?
11. Injection gate 5b: how many attempts in the full set?
12. Galaxy J6 client: what must it do, and what is the numeric gate?
13. Rust gateway: start when?
14. Skills: approve the 26 vendored skills on PROJECT-MAHIKI `claude/project-thread-lvi5kc` to push and open a PR?
15. Merges: none merged yet. Which PRs do you want merged, and in what order? (Threads may push and open PRs; merges stay with you.)
16. OS launcher and boot screen: keep on hold?
