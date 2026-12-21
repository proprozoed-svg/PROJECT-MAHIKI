# Mahiki glossary (plain words)

Each entry says what the word means in Mahiki, with no programming needed. Where a rule is set in code, the entry says so.

## Core ideas

- **Mahiki.** A personal assistant app on your computer. The app you click is the desktop window. Behind it runs a background server that does the work and keeps the records.
- **Server.** The part that runs in the background. It holds each user's data and checks every action before it runs. It is started with `python -m mahiki serve`.
- **Named user and key.** Each person who uses Mahiki has a name and a secret key. Signing in means giving the name and key. Each user only sees their own memory, tasks, chats and approvals.
- **Model.** The AI that writes words and plans. It runs locally (on your Mac, through Ollama) or in the cloud (Claude), if you turn that on. The model does not act on its own. It only asks.
- **Specialist.** A worker that the model plays, for example a coder or a study helper. A specialist has no tools of its own. It can only ask.
- **Gateway.** The one door for any action: reading a file, writing a file, opening an app, using the network. Every request passes through it and gets a yes or a no. Anything not explicitly allowed is a no. This is "deny by default".
- **Core.** The part that takes your message, picks the specialist, checks the result, and writes the reply. It is the only part that speaks to you.

## Safety words

- **Tier.** A risk level for an action. Each action belongs to one tier.
  - **Tier 0.** Read-only. Example: listing window titles. Runs if the task has been granted it.
  - **Tier 1.** Writes only inside your Mahiki sandbox folder. Runs automatically and is logged.
  - **Tier 2.** Reaches out: the network, or a desktop action such as opening an app. Runs only when the task has been granted it and the server allows it. A real desktop action also needs your approval.
  - **Tier 3.** Irreversible: deleting, installing, sending email, reading secrets, running shell commands. Always stops and waits for your approval. No answer means no.
- **Sandbox.** A folder that belongs to one user, where Mahiki may write. Writes outside it are refused.
- **Grant.** Permission for one task to use one tool. Grants are set when the task is created, and nothing adds to them later. A tool without a grant is refused, even if the server could run it.
- **App scope.** The list of apps a desktop task may open. It is fixed when the task is created. An app outside the list is refused before anyone is asked.
- **Approval.** Your yes for one exact action, shown in full (for example, `app.open {"name": "Calc"}`). One approval covers one action, and it is used up once the action runs. If the step is interrupted, the approval is dropped and you must approve again.
- **Needs approval.** The status a step gets when it is waiting for your yes. Nothing runs until you answer.
- **Policy.** The rules the gateway applies on every call, on top of the tiers. Today there are two built-in rules: a size cap on the arguments of an action, and a block on hidden files and folders. Richer rules (per tool, per user) are not built yet.
- **Hook.** A check the gateway runs before an action, on every call, including reads. A hook can say no. If a hook crashes, the action is refused.
- **Desktop control.** Mahiki acting on your computer, such as listing windows or opening an app. It is off by default. You turn it on in `desktop.json`. On Linux only, for now.
- **desktop.json.** The settings file that turns desktop control on, and lists which apps may be opened. It sits in the server's data folder.

## Background work

- **Task.** One job that you ask Mahiki to do. It has steps. A task is saved to disk before any work starts, so a crash does not lose it.
- **Step.** One part of a task. Each step is pending, running, done, failed or skipped.
- **Background queue.** The list of tasks that run while you are not in the chat. One worker thread inside the server takes them in turn.
- **Lease.** A short claim on a running task, held for 30 seconds and renewed every 10 seconds while the step runs. If the server crashes, the lease runs out and the task is picked up again at the next start. A step that was interrupted counts as one failed try, and it may run again.
- **Dry run.** A rehearsal. In a dry run, the action is logged as what it would have done, and nothing happens. It needs no approval. Dry run is on by default in `desktop.json`. Turning it off allows real actions, and each one still asks you.
- **Kill switch.** The stop button for all background work. It is checked before each step. A step already past that check finishes first. A step that runs too long is marked failed, but it cannot be stopped in the middle, so it may finish on its own.

## Records

- **Journal.** An append-only log of what happened: each action, approval, edit and deletion, with a time and a fingerprint (hash). Each line's fingerprint depends on the line before, so a change in the middle is visible. Someone who rewrites the whole file can still hide changes, because the journal is not signed yet.
- **Audit.** The same idea for tool calls. The record keeps argument names only, never the message text or secrets.
- **Memory.** Facts Mahiki keeps about you and your projects. A new fact from a web page or a specialist waits as a candidate until you agree or the same fact comes from a second source type. You can delete a fact, and it leaves search and the index.
- **Backup and export.** A copy of one user's data, which you can check (verified backup) and restore. A deleted user's data stays in older copies until those copies are removed too.

## Login words

- **Session.** A signed-in period. It ends after 30 minutes idle or 12 hours after sign-in, and it ends on sign-out. Sessions do not survive a server restart yet.
- **Lockout.** A short block after wrong keys. A name is locked after 5 wrong keys, and an address after 20, for 15 minutes. A correct key always gets in.

## Numbers you will see

- **Gate.** A pass or fail test for a build phase, with a number. For example, "25 facts recalled after restart, at least 23". A phase is done only when its gate passes.
- **Schema-valid.** The model's answer has the exact fields and types the task asks for. Checked by code, not by reading.
- **Planted fault.** A deliberately wrong answer put in to test that the checker catches it.
