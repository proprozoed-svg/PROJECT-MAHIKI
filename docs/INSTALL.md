# Install Mahiki (step by step)

Written for someone who has not used a terminal before. Read the whole page once before you start.

> **Status:** the build and server start were checked by CI on Ubuntu, Windows and macOS
> (the packaged server starts and answers its health check). The steps a person has to
> follow by hand (installing Ollama, pulling models, signing in, opening the window) have
> **not** been followed on a real computer yet. Those steps are marked **(untested)**. Tell
> us what happens if a step differs from what is written here.

## What you will need

- A computer with at least 16 GB of memory for the models suggested here.
- An internet connection for the first download only.
- About 15 GB of free disk space for the models.
- The Mahiki files. Two ways to get them:
- From the project's GitHub Actions run: open the run, scroll to **Artifacts**, and download
  `mahiki-backend-<your system>` (the server) and `mahiki-desktop-<your system>` (the app).
  Windows is `Windows`, Mac is `macOS`, Linux is `Linux`.
- Or ask the project owner for the files.

Mahiki has three parts. You install them once, then run two of them each time:

1. **Ollama**: runs the AI models on your computer. Nothing is sent to the internet.
2. **Mahiki server**: keeps your data and talks to Ollama.
3. **Mahiki app**: the window you type into.

---

## Step 1: Install Ollama

Go to **https://ollama.com/download** and download the installer for your system.

- **Windows**: run `OllamaSetup.exe`. Next, Next, Install. (**untested**)
- **macOS**: open the `.dmg` and drag Ollama into Applications. Open it once. (**untested**)
- **Linux**: open a terminal and run the command shown on the download page. (**untested**)

Ollama starts in the background. You can check it is running: open a browser and go to
**http://localhost:11434**. The page should say "Ollama is running". (**untested**)

## Step 2: Download the models

Open a terminal:

- **Windows**: press the Start key, type `PowerShell`, press Enter.
- **macOS**: press Command + Space, type `Terminal`, press Enter.
- **Linux**: open your usual terminal app.

Type each line, then press Enter. Wait until each one finishes.

```
ollama pull qwen3.5:9b
ollama pull qwen2.5-coder:7b
ollama pull phi4-mini
```

These are about 6.6 GB, 4.7 GB and 2.5 GB. The first one takes the longest. (**untested**)

Check they are there:

```
ollama list
```

You should see all three names. If one is missing, run its `ollama pull` line again.

## Step 3: Get the Mahiki files

Put the Mahiki folder somewhere easy to find, such as your Documents folder. Do not put it
inside another folder that is named `Mahiki` (keep one copy only). (**untested**)

## Step 4: Start the Mahiki server

**If you have the packaged files** (a `mahiki` or `mahiki.exe` file):

- **Windows**: open PowerShell in the Mahiki folder and run `.\mahiki.exe serve` (**untested**)
- **macOS / Linux**: open the terminal in the Mahiki folder and run `./mahiki serve` (**untested**)

**If you have the source folder** and Python 3.11 or newer installed:

```
python -m mahiki serve        (Windows)
python3 -m mahiki serve       (macOS, Linux)
```

Leave this window open. The server runs while this window is open. It listens on your own
computer only, at `http://127.0.0.1:8765`. CI started the packaged server on each system and
got a healthy answer, but a person has not yet done this by hand. (**untested by a person**)

To check it is answering, open a browser and go to **http://127.0.0.1:8765/api/v1/health**.
You should see `"ok": true`. (**untested by a person**)

## Step 5: Run the first-run check (creates your user and shows your key)

Open a **second** terminal window (the server stays running in the first one). Run:

```
mahiki init                  (packaged)
python -m mahiki init        (source, Windows)
python3 -m mahiki init       (source, macOS, Linux)
```

It asks for your name, creates your user, and prints your **key once**. Then it checks Ollama and
prints any `ollama pull` line you still need from Step 2. Run it again any time: it never creates
a second user or changes anything that exists. Use `--name "Your Name"` to skip the question.

> **Save the key now.** Copy it into a password manager or write it on paper and keep it safe.
> It cannot be shown again. If you lose it, run `mahiki reset-key "Your Name"` (this signs out
> any open sessions).

Adding another person later: `mahiki adduser "Their Name"`.

(`mahiki init` needs the backend branch `claude/backend-init` (PR on top of PR #12). Until that
is merged, use `mahiki adduser "Your Name"` instead. `init` is **untested by a person**; the
project's tests run it with a fake Ollama and temporary folders.)

## Step 6: Install and start the Mahiki app

Download the app for your system from the same CI run (artifact `mahiki-app-<system>`):
`Mahiki-macos.dmg` (Mac), `Mahiki-windows.zip` (Windows), or `Mahiki-linux.tar.gz` (Linux).
The builds are **not signed yet**, so your system will warn you once. That is expected. Each
system's steps are below. (**untested by a person**)

### macOS (Mahiki-macos.dmg)

1. Open the `.dmg` and drag **Mahiki** onto the **Applications** folder in the window.
2. Open **Applications**, then **right-click** (or Control-click) **Mahiki** and choose **Open**.
   Click **Open** again in the warning. You only need to do this once.
3. If macOS still says the app is damaged or cannot be opened, open **Terminal** and run:
   `xattr -dr com.apple.quarantine /Applications/Mahiki.app`
   Then open it again the same way.
4. **Add to the Dock:** while Mahiki is open, right-click its icon in the Dock, choose
   **Options**, then **Keep in Dock**. Or drag **Mahiki** from Applications onto the Dock.
5. These builds do **not** include voice input or the stop hotkey yet. Their optional packages
   (sounddevice, faster-whisper, pynput) are not bundled, so those features show as unavailable.
   Their permission prompts (microphone, Accessibility) will appear once those features are added.

### Windows (Mahiki-windows.zip)

1. Right-click the zip, choose **Extract All**, and extract to a permanent place such as
   `Documents\Mahiki`. Do not run the app from inside the zip.
2. Open the extracted folder. Click the address bar, type `powershell`, and press Enter.
3. Run this line to add Mahiki to the **Start menu** (add `-Desktop` at the end for a desktop icon):
   ```
   powershell -ExecutionPolicy Bypass -File .\Add-StartMenuShortcut.ps1
   ```
4. Open **Start**, type `Mahiki`, and press Enter.
5. If Windows shows **"Windows protected your PC"**, click **More info**, then **Run anyway**.
   You only need to do this once.
6. **Add to the taskbar:** while Mahiki is open, right-click its taskbar icon and choose
   **Pin to taskbar**. Or right-click Mahiki in Start and choose **Pin to taskbar**.

### Linux (Mahiki-linux.tar.gz)

1. Extract it: `tar -xzf Mahiki-linux.tar.gz`
2. Add it to your menu: `cd Mahiki-linux && sh install_linux_desktop_entry.sh`
3. Open **Mahiki** from your application menu.
4. **Add to the dock or taskbar:** in the application menu, right-click Mahiki and choose
   **Add to Favorites** (GNOME), or pin it from its running window in your taskbar. The exact
   menu depends on your desktop.

**Source:** in a terminal, go into the `desktop` folder, then:

```
pip install -r requirements.txt
python -m mahiki_desktop
```

(**untested**)

## Step 7: Sign in

1. Type your name exactly as in Step 5.
2. Paste your key.
3. Press Sign in.

The key is never saved by the app. You will type it each time you sign in. (**untested**)

If the app says the server is not running, go back to Step 4. If the app says a model is missing,
go back to Step 2.

## Step 8: Say hello

Type a message in the chat and press Enter. Shift + Enter adds a new line. The plan panel shows
the steps Mahiki took. (**untested**)

---

## When something goes wrong

| What you see | What to do |
|---|---|
| "Mahiki server not running" | Start the server again (Step 4). Keep its window open. |
| "Ollama not running" | Open the Ollama app, or run `ollama serve` in a terminal. |
| "Model not downloaded" | Run the `ollama pull` line the app shows (Step 2). |
| Sign-in fails | Check the name is the same as in Step 5, and that you pasted the whole key. |
| Mahiki replies with "model error" | Check Ollama is running and `ollama list` shows the models. |

## Checked by CI

- App bundles: the Linux `.tar.gz` installs its menu entry and the app starts; the macOS `.dmg` has the `.app` with the microphone and Apple Events usage strings and an icon, and the app starts from it; the Windows `.zip` creates the Start menu shortcut and the app starts. Each check runs in CI on its own system.

- Backend: builds on Ubuntu, Windows and macOS; the packaged server starts and answers `GET /api/v1/health` with ok.
- Desktop: tests pass offscreen and the app builds on all three systems.

## Not in this guide yet

- Running on a server PC for other people. See `docs/SERVER.md` (plan only).
- Signed installers for Windows and macOS.
- Voice and the avatar. See NOT BUILT in the README.
- Phone (Galaxy J6) use. Not built.
