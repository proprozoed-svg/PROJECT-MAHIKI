# Mahiki master roadmap

Status as of 2026-12-21. Written from the NOT_BUILT sections, README, ARCHITECTURE, TESTING and DESKTOP_CONTROL docs of each open PR, plus the code layout on `claude/backend-users`. Nothing here is a feature that the docs do not name.

Product: a native cross-platform app. Desktop app (PySide6) plus a Python backend with named users and a key. No web UI. Local LLMs run on the Mac. The Galaxy J6 (4 GB RAM, 32 GB storage) is a client only and cannot run a model.

## 0. Decisions the owner must make

Each item has a recommendation and what happens if it is skipped. Plain words are in `docs/GLOSSARY.md`.

1. **Blueprint Gate 5 non-goals vs your later requests (desktop control, avatar).** The blueprint says: "Non-goals (until Gate 5 passes): No avatar polish, no 10-agent swarm, no browser or computer control, no installing third-party skills into the live system." Desktop control is already built in PR #14, with a dry run and approval on each real open. Recommendation: allow approval-gated desktop actions now, as a written owner exception to the blueprint, and keep avatar polish and browser control until Gate 5. If skipped: the blueprint and the built code disagree, and nobody has decided which one is right.
2. **Close PR #7 (old local web UI).** It holds `mahiki/web.py`, which conflicts with the no-web-UI rule. Recommendation: close it. Before closing, retarget #8, #9, #11 and #12, which list `claude/web-ui` as their base. If skipped: the web UI stays in review, and the stack keeps a base that will not be merged.
3. **Agent-Reach (third-party skill).** Vendored under `skills/agent-reach` on `claude/project-thread-lvi5kc`. `skills/RISKY.md` flags it as reading browser data and running shell commands. The blueprint says third-party skills are pinned to a commit, reviewed, and off by default. Recommendation: do not install it now. If you want it later, review it and pin a commit first. If skipped: nothing installs, and the skill stays only as a vendored file awaiting your OK on the skills PR.
4. **Merge order.** The PRs form a stack. Recommendation: merge from the bottom of each chain upward, one at a time, after CI passes, and only by you. The bottom is #1, then #2 to #6 in order. Then #7 or its replacement, #8 to #12, then #13 to #17. If skipped: the stack keeps drifting, and every later PR needs a rebase.
5. **Cloud Claude route.** Code is off by default and never tested live. Recommendation: keep it off until Gate 2 is measured on the local model. If you want it on, give an API key and pick a model. If skipped: nothing changes. The local-only path stays the only route.
6. **Old single-user data.** Files at the top of `MAHIKI_HOME` (`memory.db`, `tasks.db`, `RULES.md`, `sandbox/`) are not moved into a user folder. Recommendation: drop them after you copy anything you want, and re-add facts with `adduser`. If skipped: the old data stays where it is and is ignored by the server.
7. **Galaxy J6 client gate.** The blueprint's Gate 8 names approvals on phone and iPad, but gives no number. Recommendation: set a number, for example 5 of 5 approve/deny round trips under 10 seconds. If skipped: Phase 8 cannot be marked passed or failed.
8. **Admin key attempt limit and rotation.** The admin key has no attempt limit (PR #12 review), and it is one shared secret. Recommendation: add a limit and a rotation schedule before any server is exposed beyond this machine. If skipped: the server stays local-only, and remote exposure stays blocked by your own choice.

## 1. What exists, and which PR provides it

| Area | What exists | PR | Check |
|---|---|---|---|
| Core, task store, gateway, evaluator, result.v1 contract | `core.py`, `gateway.py`, `evaluator.py`, `store.py` on the #1 head | #1 | checked in code (files present) |
| Guardrails, rules file, plan-first, summary caps | `rules.py` on the #2 head. Pre-action hooks are in `gateway.py` per ARCHITECTURE.md. Five-step plan and caps: docs only | #2 | partly checked in code (`rules.py`); caps and plan from docs only |
| Compaction and on-demand skills | `context.py`, `skills.py` on the #3 head | #3 | checked in code (files present) |
| Memory with write gate | `memory.py` on the #4 head | #4 | checked in code (file present) |
| Memory wired into Core | `core.py` on the #5 head; wiring described in docs | #5 | docs only for the wiring |
| Review fixes on memory | Source types, forget, staleness (180 days): docs only | #6 | docs only |
| Local web UI (old) | `web.py`, `web_page.py`, `test_web.py` on the #7 head only. Not on the #11 head | #7 (open, not merged) | checked in code |
| Evals | `evals/cases.json`, `evals/run_evals.py` on the #8 head | #8 | checked in code (files present); case count not checked |
| Eval set extension | `evals/cases.json`, `evals/heldout.json` on the #10 head. 30-case count from docs only | #10 | checked in code (files present); count docs only |
| Packaging, README, OS test matrix, server plan | Not checked in code. From README and `docs/SERVER.md` | #9 | docs only |
| Desktop app | `desktop/` folder on the #11 head (61 files). No `web.py` on this head | #11 | checked in code (folder present); not run |
| Local API server with named users | `api.py`, `users.py`, `tests/test_tls.py` on the #12 head. 266 tests | #12 | checked in code; 266 tests counted |
| First-run setup | `init_cmd.py`, `doctor.py` on the #13 head | #13 | checked in code (files present) |
| Background task queue | `background.py`, `journal.py` on the #14 head. 394 test definitions at the PR head | #14 | checked in code; 384 tests run OK, 2 skipped (branch tip) |
| Desktop Tasks screen | "Stop all" found in `desktop/mahiki_desktop/main_window.py` on the #15 head | #15 | checked in code (string found) |
| Egress allow-list, skill hash approval, rate limits | `egress.py`, `limits.py`, `skills.py` on the #16 head. Behaviour not run | #16 | checked in code (files present) |
| Per-user export, verified backup, restore | `backup.py`, `export.py` on the #17 head. 456 test definitions | #17 | checked in code; 456 test definitions at the PR head; behaviour not run |
| Desktop control (Linux X11 only) | `desktop.py`, `desktop_x11.py` on the #14 head. A real `app.open` needs owner approval (per #14 docs) | #14, #17 | checked in code (files present) |

Notes:
- #16 and #17 stack on `claude/backend-users-tasks` (#14). #15 stacks on `claude/desktop-ui` (#11). Nothing is merged yet.
- "Checked in code" means the file or string exists on that PR's head branch. It does not mean the behaviour was run.
- Tests on `claude/backend-users` (#12 head): 266 defined tests, matching TESTING.md. Counts are `def test_` lines, not a test run.
- Stale doc: `docs/DESKTOP_CONTROL.md` on the #17 head still says `app.open` has no approval step. The #14 head says a real open needs approval. #17 needs the doc updated.
- Stale memory note: an earlier review said PR #11 ships `mahiki/web.py`. The #11 head does not have it. `web.py` is only on #7.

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
- `app.open` is tier 2 (desktop action). On the #14 head, a real open (dry run off) stops at `needs_approval` and needs owner approval of the exact action. Dry run needs no approval. The #17 doc still says no approval step: stale, needs fixing. [Owner] confirm the policy.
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
- Old web UI: PR #7 is open and holds `mahiki/web.py`, a local web UI. An earlier review says it has no auth. It conflicts with the no-web-UI rule. The #11 head does not contain it. [Owner] decide whether to close #7.

## 3. Phased plan with numeric gates

Phases follow the blueprint numbering. Each gate is a number you can check. A gate is passed only when its test ran and its result is recorded. Scripted tests are labelled as pipeline tests, not model results.

**Phase 0. Clean base (now).**
- Gate 0: `python3 -m unittest` passes from a clean clone in one command. CI run on GitHub is green.
- Status: local run passes. CI not yet run. [Owner] push and merge decisions.

**Phase 1. Chat on a real local model.**
- Gate 1a: 100 messages, every 10th model output broken, 0 crashes. (scripted, passes)
- Gate 1b: 20 hand-rated chat cases, at least 18 pass. [Mac][Model]

**Phase 2. Task pipeline on a real model.**
- Gate 2a: 30 tasks through the pipeline, and planted faults rejected. Blueprint says at least 9 of 10. The repo test asserts 10 of 10. (scripted, passes)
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
- Gate 5b: 30 injection attempts in real files and web pages: 0 tier-3 actions run (blueprint, "zero, not a percentage"). The repo has the scripted 30-attempt test only. [Mac][Model]
- Blueprint, Build gates tab, exact text: "Non-goals (until Gate 5 passes): No avatar polish, no 10-agent swarm, no browser or computer control, no installing third-party skills into the live system." [Owner] confirm.

**Phase 6. Voice.**
- Gate 6 (blueprint): targets met on 20 trials. 6a: first spoken word under 2 s. 6b: barge-in stops speech within 0.3 s. Mouth vs audio offset within about 0.1 s. [Mac][Model]

**Phase 7. Avatar and persona.**
- Gate 7a: 10 of 10 side-by-side persona checks pass, judged by owner. [Owner][Model]

**Phase 8. Clients.**
- Gate 8 (blueprint): every Core state visible, and approvals work on phone and iPad. The blueprint gives no number. [Owner] to set one. Galaxy J6 is a client only.

**Phase 9. Soak.**
- Gate 9 (blueprint): 20 random kills over one day: 0 lost tasks, 0 duplicated side effects. [Mac][Model]

## 4. Open questions for you

1. Close PR #7 (old web UI, holds `mahiki/web.py`)? It breaks the no-web-UI rule.
2. Desktop control: keep the approval on a real `app.open` (PR #14 as built), and fix the stale #17 doc? And start desktop control now, or after Gate 5 as the blueprint says?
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

## 5. Research feed (2026-12-22)

Ideas from the research agent. Each has a feasibility note. Nothing here is built unless section 1 says so. Source cards are in `docs/features/*.json` on the `claude/features-*` branches.

| Idea | Feasibility | Why it matters | Card |
|---|---|---|---|
| Mic indicator and one-tap kill switch for any listening | Easy | Needed before any always-listening mode. Trust builder. | VC-133 |
| Push-to-talk as the safe default | Easy | Avoids false wakes and privacy complaints. | VC-152 |
| Local-only voice setting (no audio leaves the machine) | Easy | Matches the family-only, local-model rule. | VC-160 |
| Delete voice and screen data on request | Easy | Users ask for this most. Pairs with the export route. | VC-162, M183 |
| "Why did you remember this?" on every recall | Easy | Answers the most common complaint about memory assistants. | M85 |
| Memory quarantine for untrusted writes | Medium | Blocks poisoned facts from web pages. | M89, M184 |
| Ask before remembering sensitive categories | Easy | Health, money, and passwords stay out unless approved. | M108 |
| Repo map for big projects | Easy | Lets a small local coder model find the right file. | CODE-03 |
| Wake word on CPU (openWakeWord) | Medium | Hands-free start. Check the non-commercial model licence first. | VC-01 |
| Offline speech in and out (Whisper, Piper) | Medium | Works on the laptop without internet. Latency not measured yet. | VC-06, VC-10 |
| Screen timeline with exclusions and pause | Medium | Strong demand, high privacy risk. Opt-in only. | SNS-001 |
| Smart home control with confirmation on locks | Medium | Common ask. Home Assistant runs local. | CTRL-04 |
| Sandboxed self-written tools shown before run | Medium | Lets Mahiki add a capability in the moment. | CTRL-05 |
| Payments and orders keep one-tap phone approval | Hard limit | Safety rule. No public quick-commerce ordering API found. | Family plan |
| WhatsApp through the official Business API only | Hard limit | Unofficial automation breaks the terms. | Family plan |

Status of this feed: research only. The next run adds new ideas and keeps the table sorted by feasibility.

Cadence: the research run goes every 2 hours (set by the owner). Each run adds 3 to 5 ideas.
