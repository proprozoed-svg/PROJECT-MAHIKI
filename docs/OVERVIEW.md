# Mahiki in one page

Checked on 2026-12-21 against the PR heads. Every command in the try-it list was run in a temp folder in this container. Each line says which PR head it ran on.

## What Mahiki is

- A personal assistant that runs on your computer.
- You talk to it in a desktop app.
- A background server does the work. It keeps each person's data separate.
- The AI runs on your own machine, not in the cloud. The cloud is optional and off.
- No web page. The desktop app is the only front end.

## What runs where

| Part | Where it runs | Status |
|---|---|---|
| Background server | Your Mac (later, one server PC) | Built. Tested on Linux only |
| Local AI models | Your Mac, through Ollama | Not run yet on a real model |
| Desktop app | Mac, Windows or Linux, built with PySide6 | Built. Not checked by eye on a real screen |
| Galaxy J6 | A client only | Not built. 4 GB RAM cannot run a model |

## What works today, and the command to try it

- **Create a user with a key.**
  `python3 -m mahiki adduser NAME`
  Ran. Prints the key once. Keep it.
- **Start the server.**
  `python3 -m mahiki serve --port 8765`
  Ran. Listens on this machine only.
- **Check the machine.** Read-only, no network.
  `python3 -m mahiki doctor`
  Ran (on the #13 head). Prints PASS and WARN lines with a fix for each WARN.
- **First-run setup.**
  `python3 -m mahiki init`
  Ran (#13 head) in a temp folder. Created the user, printed the key once, reported that Ollama is not running, and printed next steps.
- **See the background task templates.**
  `python3 -m mahiki task templates`
  Ran. Lists `list-windows`, `open-app`, `open-app-and-list`.
- **Check the kill switch.** Stops all background work when on.
  `python3 -m mahiki kill status`
  Ran. Prints "Kill switch off".
- **Make a background task (dry run, nothing really opens).**
  `python3 -m mahiki task new --user NAME open-app-and-list --app Editor`
  Ran (#14 head). Prints "dry run (nothing is opened)". It asks for the key first.
- **Terminal chat for one user.**
  `python3 -m mahiki chat --user NAME`
  Ran (#13 head). It asks for the key, then takes messages. With no Ollama running, the reply says the model failed. That is the expected result here.
- **Run the tests.**
  `python3 -m unittest`
  Ran on the #14 branch tip: 384 tests, OK, 2 skipped.
- **Check the local models (needs Ollama running).**
  `python3 scripts/check_models.py`
  Ran (#14 head). Prints `FAIL server not reachable at http://localhost:11434` because Ollama is not running in this container. That is the correct failure message. It passes only on a Mac with Ollama and the models.
- **Open the desktop app with no server (scripted data).**
  `python -m mahiki_desktop --mock`
  Ran (#11 head) offscreen. It ran 15 seconds with no crash. This needed PySide6 and the Qt system libraries (libEGL and others) on Linux. Its unit tests: 158 ran, OK, 5 skipped.

## What does not exist yet

- Real AI model results. Gates 1 and 2 need a real model on your Mac.
- The memory gate on a real run. Scripted only.
- The cloud Claude route. Off, and never tested live.
- Voice, avatar and vision.
- Desktop control on Mac or Windows. Linux only, and off by default.
- Installers, signing and autostart.
- A Galaxy J6 client.
- Sign-in that survives a server restart.
- A web page. That is not planned.

## The 5 most valuable next steps

1. Run `scripts/check_models.py` on your Mac with Ollama and the models pulled. This is the first real test of the AI.
2. Make the owner decisions in `docs/ROADMAP.md` section 0. Start with desktop control and the Gate 5 exception.
3. Close PR #7 and retarget the PRs that depend on it. This removes the old web UI.
4. Run the desktop app on a real Mac screen and check it by eye.
5. Decide the admin key limit and the TLS setup before any server is reachable from another device.

Full detail: `docs/ROADMAP.md`. Plain-words terms: `docs/GLOSSARY.md`.
