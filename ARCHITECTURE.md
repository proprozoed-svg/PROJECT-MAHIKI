# Architecture (first slice, blueprint Phases 0-2)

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

## Not built yet (later phases)

- Local model adapter (Qwen): needs the machine and a chosen model.
- Circuit breaker and fallback model (Phase 3).
- Memory with write gate and delete test (Phase 4).
- Voice, vision, avatar, UI (Phases 6-8).
- Network tools (tier 2) and any tier-3 handler. Both are denied with no implementation.
