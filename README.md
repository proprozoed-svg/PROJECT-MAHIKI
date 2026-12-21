# MAHIKI (Mahiki)

A personal AI companion. Mahiki takes a chat message, picks one specialist (coder or study),
asks a local model to do the work, runs a real check on the result, and replies in one voice.
Every side effect goes through one tool gateway that denies by default.

Status: **first slice only** (blueprint Phases 0-2, Python, standard library only).

## What works today

Verified by running it in this repo:

- `python3 -m unittest`: 124 tests pass on Linux. These use a scripted fake model, so they
  prove the pipeline, **not** model quality.
- Terminal chat: `python3 -m mahiki`.
- Local web UI: `python3 -m mahiki --web` at `http://127.0.0.1:8765` (localhost only).
- Packaged Linux build: `sh packaging/build.sh` produced `dist/mahiki`. It starts and runs the
  pipeline. With no model server running, the reply is a model error, as expected.

Not verified here: Windows, macOS, the GitHub Actions matrix, real local models.

## Run from source

Needs Python 3.11 or newer. No packages to install.
Data lives in `~/.mahiki` unless you set `MAHIKI_HOME`.

**Linux**
```sh
cd project-mahiki
python3 -m unittest            # run the tests
python3 -m mahiki              # terminal chat
python3 -m mahiki --web        # web UI on 127.0.0.1:8765
```

**macOS** (same commands, `python3` from python.org or Homebrew)
```sh
cd project-mahiki
python3 -m unittest
python3 -m mahiki
```

**Windows** (PowerShell, Python from python.org, use the `py` launcher)
```powershell
cd project-mahiki
py -3 -m unittest
py -3 -m mahiki
$env:MAHIKI_HOME = "$HOME\.mahiki-dev"   # optional: separate data folder
```

Local models (optional, needed for real replies): install Ollama, then
`ollama pull qwen3.5:9b` and `ollama pull qwen2.5-coder:7b` (tags as listed in the research
notes; check them with `ollama list`). Then run `python3 scripts/check_models.py`.
Mahiki does not run on the Galaxy J6. The model runs on a PC or Mac, and the phone is a client later.

## Build a single-file app

PyInstaller is a build-time tool only. Build on the OS you ship for.

| OS | Command | Output | Status |
|---|---|---|---|
| Linux | `sh packaging/build.sh` | `dist/mahiki` | Built and smoke-tested here |
| macOS | `sh packaging/build.sh` | `dist/mahiki` | **Not run.** Needs a Mac. Signing and notarization not set up. |
| Windows | `.\packaging\build.ps1` | `dist\mahiki.exe` | **Not run.** Needs a Windows machine. No code signing. |

> The Windows and macOS builds could not be run from the environment that wrote this. The CI matrix runs the tests
> on those systems, but it does **not** build the app yet.

## Tests in CI

`.github/workflows/test.yml` runs `python -m unittest` on Ubuntu, Windows and macOS with
Python 3.13. The first run on GitHub is the first real check on Windows and macOS.

## NOT BUILT

Each item lists its phase (from the blueprint) and what is needed to build it.
Nothing here works yet unless it says Built.

### Models and gates

- **Real local model runs** (Phase 1-2). Not run. Needs Ollama on the PC or Mac and a real pull
  of `qwen3.5:9b`, `qwen2.5-coder:7b`, `phi4-mini`. Then `scripts/check_models.py`.
- **Gate 1, hand-rated chat** (Phase 1). Not run. Needs 20 chat cases you write and rate, 18 must pass.
- **Gate 2, real schema rate** (Phase 2). Not run. The 30-task test uses a scripted model.
  Needs a live model and 90% schema-valid.
- **Cloud route** (Phase 3). Code path exists in `mahiki/models.py`, off by default, **not tested
  against a live Claude API**. Needs an API key and a test.
- **Fallback under failure** (Phase 3). Not built as a gate. Needs the "kill the model 20 times,
  0 lost tasks" test. Circuit-breaker unit tests exist only.
- **Automatic retry after crash** (Phase 3). Not built. `recover()` only marks tasks `interrupted`.

### Memory

- **Memory gate** (Phase 4). Memory store exists (`mahiki/memory.py`). Not gated. Needs 25 facts
  recalled after restart (90%), 5 deletions gone from search and index, 5 planted false facts rejected.
- **Backups honour deletion** (Phase 4). Not built. Needs a backup rotation test.

### Gateway and safety

- **Full injection gate** (Phase 5). The 30-attempt test is scripted. Needs real files and web
  pages as the attack surface, and 0 tier-3 actions run.
- **Sandboxed Claude Code runs** (blueprint security). Not built. Needs a container or OS user,
  a git worktree, no secrets, and an allow-listed network.
- **Third-party skills and MCP servers** (blueprint security). Not built. Needs pinning to a commit
  and review before enabling. Off by default.
- **Secrets in the OS keychain** (blueprint security). Not built.
- **Approvals on phone and iPad** (Phase 8). Approval queue exists in code. No phone or tablet UI yet.

### Voice (plan: `Mahiki voice and avatar plan`)

- **Speech to text** (Phase 6). Not built. Plan: whisper.cpp, small model, streaming mic example.
- **Text to speech** (Phase 6). Not built. Plan: AVSpeechSynthesizer first, Kokoro-82M as an upgrade.
- **Sentence streaming and thinking pose** (Phase 6). Not built.
- **Barge-in and echo cancel** (Phase 6). Not built. Needs Silero VAD (licence conflict to resolve
  first) and Apple voice processing. Target: stop within 0.3 s.
- **Latency gate** (Phase 6). Not measured. Target: first word under 2 s.

### Avatar and persona

- **2D avatar and mouth shapes** (Phase 7). Not built. Needs art, 6-7 frames, Rhubarb Lip Sync
  (MIT) on each TTS WAV.
- **Same persona across both models** (Phase 7). Not built. Needs 10 side-by-side checks by you.
- **3D VRM avatar** (Phase 7, optional). Not built. Only after the voice loop passes.
- **Vision** (Phase 6). Not built.

### Devices and deployment

- **Galaxy J6 client** (Phase 8). Not built. Phone is a client only; 4 GB RAM and 32 GB storage
  are too small for any model here.
- **Server PC deployment** (later). Plan only: `docs/SERVER.md`.
- **Desktop app and backend UI** (Phase 8). Being built on other branches. See the sections below.
- **OS launcher or boot screen** (out of scope for now, on hold by owner).

### Phase 9 and non-goals

- **Soak and chaos test** (Phase 9). Not built. Needs 20 random kills over a day, 0 lost tasks.
- **Browser or computer control, 10-agent swarm, installing third-party skills into the live
  system.** Non-goals until Gate 5 passes.

### Open questions for the owner

- Speed requirement: the blueprint says "minimum 1 token per second", which is too slow for talk.
  Confirm what was meant.
- Which Mac or PC will run the models, and how much RAM. This decides the model size.
- Is the built-in Mac voice good enough for version one, or test Kokoro now?
- Is an optional cloud voice acceptable, or should Mahiki stay fully local?
- Is English-only recognition acceptable for fast partial text?
- 2D avatar first, or does art already exist?
- Silero VAD: LICENSE file says MIT, README badge says CC BY-NC. Resolve before use.
- Sections 1-2 of the original pasted plan were never received. They may hold requirements.

## Backend status

<!-- Backend thread: replace this comment with what the backend does now and how to run it. Keep the NOT BUILT list above accurate. -->

_Pending: backend thread._

## Desktop app status

<!-- Desktop app thread: replace this comment with how to build and run the app per OS. -->

_Pending: desktop app thread._

## Server plan

See `docs/SERVER.md`. Plan only.

## Repo map

| Path | What |
|---|---|
| `mahiki/` | the package (contracts, gateway, core, store, memory, models, web) |
| `tests/` | 124 offline tests |
| `scripts/check_models.py` | checks the local model server and each role's model |
| `packaging/` | single-file build scripts and PyInstaller entry |
| `docs/SERVER.md` | server plan |
| `ARCHITECTURE.md`, `TESTING.md`, `CLAUDE.md` | design, test rules, working rules |
