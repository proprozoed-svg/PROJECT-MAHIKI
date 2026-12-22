# Architecture (first slice, blueprint Phases 0-2)

## Interface

The backend is a local server. `mahiki/api.py` serves JSON API v1 (contract: docs/API.md) on
127.0.0.1. Every call goes through `mahiki/service.py`, which takes the acting user first and
reads only that user's `mahiki/workspace.py` folder. There is no web page.

## Flow

```
chat message
  -> Core.route()            picks ONE specialist (coder or study)
  -> TaskStore               task saved to SQLite before any work
  -> Core.request_for()      acceptance checks written here, before work starts
  -> Specialist.run()        model call, output must be result.v1 JSON
  -> ToolGateway.call()      fs.write only, inside the sandbox, only if allow-listed
  -> judge()                 executable checks decide pass or fail
  -> Core writes the reply   one voice, always
```

## Parts

| File | Role | Rust candidate? |
|---|---|---|
| `mahiki/contracts.py` | result.v1 types and validation | no (small, pure) |
| `mahiki/gateway.py` | deny-by-default tool policy, sandbox path checks, audit | **yes**: security-critical, fixed interface |
| `mahiki/evaluator.py` | acceptance checks, command runner (allow-listed) | **yes**: the command runner is a Rust candidate |
| `mahiki/store.py` | durable task and step store (SQLite) | maybe later |
| `mahiki/adapters.py` | model adapters behind one `complete()` method | no: HTTP clients stay in Python or move with the models |
| `mahiki/specialists.py` | workers with no tools | no |
| `mahiki/core.py` | routing, orchestration, replies | no: keep it simple |

The Rust candidates sit behind plain interfaces (`ToolGateway.call`, `run_command`), so a
Rust version can replace one file without touching Core.

## Models: local first

- `mahiki/models.py` builds the stack. Route 1 is **local**: an OpenAI-compatible server (Ollama on 11434 or llama.cpp on 8080). Default model `qwen2.5` is a placeholder until you confirm the exact Qwen tag.
- Route 2 is **cloud (Claude)**, optional, off unless `MAHIKI_ENABLE_CLOUD=1` and `ANTHROPIC_API_KEY` is set.
- `mahiki/resilience.py` `RoutedModel`: tries routes in order. Each route has its own circuit breaker (3 failures opens, 30 s cool-down, one trial call) and a cached health check (10 s). A broken route never blocks another.

## Decisions

- **Python first, stdlib only.** Fastest route to a working slice. No FastAPI yet: the slice has no server.
- **SQLite, not Postgres.** One file, no server, enough for one user. Blueprint says move only when measured.
- **Gateway is the only door.** Specialists return data. Core asks the gateway for writes.
- **Idempotent writes.** `steps` table with a primary key: a retry does not write twice.
- **Crash recovery is a mark, not a re-run.** `Core.recover()` marks unfinished tasks `interrupted`. Automatic retry needs the fallback work of Phase 3.
- **Two specialists, one checked output type.** Coder writes one file. Study returns claims only.

## Guardrails, rules, plan (added in this round)

- **Pre-action hooks** (`ToolGateway.add_hook`): run on every call, reads included, after the allow-list and before tier and approval. A hook returns a reason to deny. A hook that crashes fails closed. External tools (for example MCP) enter only through `register_tool`, so they get the same checks.
- **Rules file** (`mahiki/rules.py`): `~/.mahiki/RULES.md`, loaded once per session, capped at 200 lines, placed first in every specialist prompt so the prefix stays stable.
- **Summary-only results**: result.v1 caps claims at 20 (400 chars each) and `self_report` at 280 chars. Long working gets rejected, not stored.
- **Plan-first**: every task gets five tracked steps (read, draft, apply writes, run checks, reply). Each step is `pending`, `running`, `done`, `failed`, or `skipped`, saved in SQLite and shown in the reply.
- **Model roles** (`mahiki/models.py`): study uses `MAHIKI_CHAT_MODEL` (default `qwen3.5:9b`), coder uses `MAHIKI_CODE_MODEL` (default `qwen2.5-coder:7b`), and both fall back to `MAHIKI_SMALL_MODEL` (default `phi4-mini`). Defaults are unverified against the Ollama registry, so check with `ollama list` after pulling.

- **Compaction** (`mahiki/context.py`): recent turns fit in a character budget. Older turns fold into one-line notes, capped separately. Compaction is deterministic, with no model call.
- **Stable prefix**: the system prompt (rules plus specialist instructions) is identical for every task. History and skills go in the user message, so prompt caching keeps working.
- **Skills on demand** (`mahiki/skills.py`): the index holds only name, description and triggers. A body is read only when a trigger appears in the goal, with at most 3 per task and 4000 chars each.

## Memory (wired into Core on claude/memory-core)

- `mahiki/memory.py`: every entry keeps text, source, author, time and status.
- **Write gate**: user and core writes are accepted at once. Anything from a web page or specialist is a candidate, and it is recalled only after your OK or the same fact from two different sources.
- **Recall** returns accepted entries only, needs at least half the query words to match, and returns nothing when there is no match.
- **Delete** removes the row. Gate 4 tests cover 25 recalls, 5 deletions, and 5 planted false facts.
- Auto-accept needs the same fact from two different source TYPES (for example web and specialist). Two sites of one type are not enough.
- `forget #<id>` deletes a fact. Entries older than 180 days are flagged STALE in the prompt.
- Residual risk: a planted fact repeated from two different types would still be accepted.

## Not built yet (later phases)

- Local model adapter (Qwen): needs the machine and a chosen model.
- Circuit breaker and fallback model (Phase 3).
- Memory with write gate and delete test (Phase 4).
- Voice, vision, avatar, UI (Phases 6-8).
- Network tools (tier 2) and any tier-3 handler. Both are denied with no implementation.

## Desktop app (desktop/): PySide6 exception

- The core (`mahiki/`) stays standard library only. The desktop app is a separate frontend in `desktop/`.
- **Why PySide6:** the user asked for a native desktop app on Windows, Linux and macOS with no web UI. Qt is the one mature Python toolkit that gives native windows on all three. The standard library has no GUI toolkit (`tkinter` is too thin for the chat, plan and approval screens). Nothing in `mahiki/` imports it.
- **Why keyring** (`desktop/requirements.txt`): the computer's device key has to survive a restart, and the standard library cannot reach the Windows, macOS or Linux credential stores. Without it the key is held in memory and typed again each start. Desktop only; the user's own key is never stored.
- The UI talks to the backend only through `desktop/mahiki_desktop/api.py`, so the Qt dependency does not leak into the core.
- **Optional `keyring` (desktop only):** keeps this computer's device key in the OS keyring. Why: the device key is typed once, not on every launch. Not required: without it the key is kept in memory for the run (`desktop/mahiki_desktop/keystore.py`).

## Voice (desktop/): optional audio packages

- **Why:** local speech-to-text, so voice input works offline on the user's computer with no cloud service. faster-whisper runs Whisper models locally. sounddevice captures the microphone.
- **Optional, not installed:** both packages are imported only when the user picks faster-whisper in Settings. They are not in `desktop/requirements.txt`. The app works without them, and the Voice screen names the exact install command when one is missing.
- **Off by default.** The default engine is "none".

## Desktop: optional system-wide hotkey (pynput)

Reason: a stop key that works while another window has focus is a safety control, and no standard-library
API can watch the keyboard globally. `pynput` is the usual cross-platform choice. It is imported only when
the user turns the hotkey on in Settings, is not in `desktop/requirements.txt`, and the app runs without it.
The interface is `desktop/mahiki_desktop/hotkey.py`. It stops nothing else: the key only sends the same
"Stop all my tasks" request the button sends, for the signed-in user's own tasks.

