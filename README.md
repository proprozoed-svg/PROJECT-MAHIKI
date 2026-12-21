# MAHIKI (Mahiki)

A personal AI companion. Mahiki takes a chat message, picks one specialist (coder or study),
asks a local model to do the work, runs a real check on the result, and replies in one voice.
Every side effect goes through one tool gateway that denies by default.

Parts in this repo:

- **Backend** (`mahiki/`): stdlib-only Python. Named users, HTTP API, terminal chat. API contract: [docs/API.md](docs/API.md).
- **Desktop app** (`desktop/`): PySide6 (Qt) frontend. Talks only to the backend API.
- **Packaging** (`packaging/`): PyInstaller builds for both.
- **Server plan** (`docs/SERVER.md`): one server-grade PC. Plan only.

## What was verified

Run locally on Linux (Python 3.13):

- Backend tests: `python3 -m unittest`, 167 tests OK, offline. Scripted fake models prove the pipeline, **not** model quality.
- Desktop tests: 52 OK, 2 skipped. The end-to-end test against the backend passed (2 of 2).
- Backend packaged build (`dist/mahiki`): `adduser` worked, and the health check passed.
- Desktop packaged build (`dist/Mahiki/`): ran with `--mock` for 15 s without crashing.

Run in GitHub Actions on Ubuntu, Windows and macOS (commit `2f259562`, PR #9):

- Backend unit tests: passed on all three.
- Desktop tests and desktop build: passed on all three. Each build is uploaded as an artifact.
- Backend build and health check: passed on all three. The packaged server starts, answers `GET /api/v1/health`, and is stopped.

**Still not verified:** a person has not opened the desktop window on Windows or macOS. Real local models have not run. Signing and notarization are not set up. The steps in `docs/INSTALL.md` have not been followed on a real computer.

## Run from source

Needs Python 3.11 or newer for the backend. Data lives in `MAHIKI_HOME` (default `~/.mahiki`).

**Backend, any OS** (no packages to install):
```sh
python3 -m unittest                       # tests, from the repo root
python3 -m mahiki adduser "Your Name"     # prints a key once. Keep it.
python3 -m mahiki serve                   # API at http://127.0.0.1:8765/api/v1
python3 -m mahiki chat --user "Your Name" # terminal chat (key from MAHIKI_KEY or a prompt)
```
On Windows use `py -3 -m ...` (or `python -m ...`). Set the data folder with
`$env:MAHIKI_HOME = "$HOME\.mahiki-dev"` in PowerShell, or `export MAHIKI_HOME=...` on Linux and macOS.

**Desktop app, any OS:**
```sh
cd desktop
pip install -r requirements.txt
python -m mahiki_desktop --mock           # scripted backend, no server needed
python -m mahiki_desktop                  # talks to the server set in Settings
```
Desktop tests (from `desktop/`): `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t .`
On Linux the Qt libraries must be present (libegl1, libxkbcommon0, libdbus-1-3, libfontconfig1, libgl1).

**Local models (optional, for real replies):** install Ollama, then pull the model tags
(`ollama pull qwen3.5:9b`, `ollama pull qwen2.5-coder:7b`, `ollama pull phi4-mini`).
Check them with `python3 scripts/check_models.py`. The phone is a client later; models run on a PC or Mac.

## Build single-file apps

PyInstaller is a build-time tool only. Build on the OS you ship for.

| Output | Linux | macOS | Windows |
|---|---|---|---|
| Backend `mahiki` | `sh packaging/build.sh` → `dist/mahiki` (**built and health-checked here and in CI**) | `sh packaging/build.sh` → `dist/mahiki` (**built and health-checked in CI**) | `.\packaging\build.ps1` → `dist\mahiki.exe` (**built and health-checked in CI**) |
| Desktop `Mahiki` | `sh packaging/build_desktop.sh` → `dist/Mahiki/` (**built here and in CI**) | `sh packaging/build_desktop.sh` → `dist/Mahiki/` (**built in CI**) | `.\packaging\build_desktop.ps1` → `dist\Mahiki\Mahiki.exe` (**built in CI**) |

- Desktop builds are folders, not single files, because Qt loads many libraries.
- No code signing or notarization yet. macOS will need a Developer ID and notarization before it opens cleanly for others. Windows will show a "unknown publisher" warning.
- CI (`.github/workflows/test.yml`) has three jobs on Ubuntu, Windows and macOS: `unit` (backend tests), `desktop-build` (desktop tests, build, artifact upload), and `backend-build` (backend build, start the packaged server, check `/api/v1/health`, stop, artifact upload). Artifacts are named `mahiki-desktop-<OS>` and `mahiki-backend-<OS>`.
- Built artifacts are not signed. Windows may warn about an unknown publisher. macOS needs a right-click → Open the first time.

## NOT BUILT

Each item lists its phase (from the blueprint) and what is needed to build it.
Nothing here works yet unless it says Built.

### Models and gates

- **Real local model runs** (Phase 1-2). Not run. Needs Ollama on the PC or Mac with the models pulled, then `scripts/check_models.py`.
- **Gate 1, hand-rated chat** (Phase 1). Not run. Needs 20 chat cases you write and rate; 18 must pass.
- **Gate 2, real schema rate** (Phase 2). Not run. The 30-task test uses a scripted model. Needs a live model and 90% schema-valid.
- **Cloud route** (Phase 3). Code path exists (`mahiki/models.py`), off by default, **not tested against a live Claude API**. Needs an API key and a test.
- **Fallback under failure** (Phase 3). Circuit-breaker unit tests only. Needs the "kill the model 20 times, 0 lost tasks" test.
- **Automatic retry after crash** (Phase 3). Not built. `recover()` only marks tasks `interrupted`.

### Users, memory and server

- **Remote access on a server PC.** `serve --allow-remote` exists, but there is no TLS, no login rate limit, and tokens live only in memory. Needs TLS (or a tunnel) and rate limiting. See `docs/SERVER.md` (plan).
- **Lost key recovery.** A lost key cannot be reset. Needs an admin reset command.
- **Token persistence.** Tokens end on restart. Needs hashed tokens in SQLite if wanted.
- **Migration.** Old single-user data at the top of `MAHIKI_HOME` is not moved into a user folder. Re-add facts after `adduser`.
- **Memory gate** (Phase 4). Store exists (`mahiki/memory.py`). Not gated. Needs 25 facts recalled after restart (90%), 5 deletions gone from search and index, 5 planted false facts rejected.
- **Backups honour deletion** (Phase 4). Not built. Needs a backup rotation test.

### Gateway and safety

- **Full injection gate** (Phase 5). The 30-attempt test is scripted. Needs real files and web pages as the attack surface, and 0 tier-3 actions run.
- **Sandboxed Claude Code runs** (blueprint security). Not built. Needs a container or OS user, a git worktree, no secrets, and an allow-listed network.
- **Third-party skills and MCP servers** (blueprint security). Not built. Needs commit pinning and review. Off by default.
- **Skills from `skills/`.** Not wired in. The backend reads only each user's `skills/` folder.
- **Secrets in the OS keychain** (blueprint security). Not built.

### Desktop app

- **Desktop app on a real display.** Tests run offscreen. Not checked by eye on Windows or macOS. Screenshots are in `desktop/screenshots/`.
- **Desktop signing and installers.** Not built. No signing, notarization, MSI, DMG, AppImage or .deb.
- **Desktop autostart.** Not built.
- **Approvals on the Galaxy J6 or iPad** (Phase 8). Desktop approvals exist. No phone or tablet client yet.

### Voice (plan: "Mahiki voice and avatar plan")

- **Speech to text** (Phase 6). Plan: whisper.cpp, small model, streaming mic example.
- **Text to speech** (Phase 6). Plan: AVSpeechSynthesizer first, Kokoro-82M as an upgrade.
- **Sentence streaming and thinking pose** (Phase 6).
- **Barge-in and echo cancel** (Phase 6). Needs Silero VAD (licence conflict to resolve first: LICENSE says MIT, README badge says CC BY-NC) and Apple voice processing. Target: stop within 0.3 s.
- **Latency gate** (Phase 6). Not measured. Target: first word under 2 s.

### Avatar, vision and persona

- **2D avatar and mouth shapes** (Phase 7). Needs art, 6-7 frames, Rhubarb Lip Sync (MIT) on each TTS WAV.
- **Same persona across both models** (Phase 7). Needs 10 side-by-side checks by you.
- **3D VRM avatar** (Phase 7, optional). Only after the voice loop passes.
- **Vision** (Phase 6). Not built.

### Devices and deployment

- **Galaxy J6 client** (Phase 8). Not built. The phone is a client only; 4 GB RAM and 32 GB storage cannot run any model here.
- **Server PC deployment** (later). Plan only: `docs/SERVER.md`.
- **OS launcher or boot screen** (out of scope for now, on hold by owner).
- **Old backend-only web UI** was removed in the backend branch. The desktop app replaces it.

### Phase 9 and non-goals

- **Soak and chaos test** (Phase 9). Needs 20 random kills over a day, 0 lost tasks.
- **Browser or computer control, 10-agent swarm, installing third-party skills into the live system.** Non-goals until Gate 5 passes.
- **Rust gateway.** Not started. Python only.

### Open questions for the owner

- Speed requirement: the blueprint says "minimum 1 token per second", too slow for talk. Confirm what was meant.
- Which Mac or PC will run the models, and how much RAM. This decides the model size.
- Is the built-in Mac voice good enough for version one, or test Kokoro now?
- Is an optional cloud voice acceptable, or should Mahiki stay fully local?
- Is English-only recognition acceptable for fast partial text?
- 2D avatar first, or does art already exist?
- Silero VAD licence: resolve before use.
- Sections 1-2 of the original pasted plan were never received. They may hold requirements.

## Repo map

| Path | What |
|---|---|
| `mahiki/` | backend package: api, service, users, workspace, core, gateway, memory, models |
| `tests/` | backend tests (offline) |
| `desktop/` | PySide6 desktop app and its tests |
| `packaging/` | PyInstaller entry scripts and build scripts, backend and desktop |
| `scripts/check_models.py` | checks the local model server and each role's model |
| `docs/API.md`, `docs/SERVER.md` | API contract; server plan |
| `ARCHITECTURE.md`, `TESTING.md`, `CLAUDE.md` | design, test rules, working rules |
