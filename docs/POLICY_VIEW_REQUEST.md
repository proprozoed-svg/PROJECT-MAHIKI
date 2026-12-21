# Policy view: waiting on a route (desktop app)

**Status:** not built. The desktop app has no Policy screen yet.

**Why:** PR #16 documents `policy.json` as owner command line only
(`python -m mahiki policy check --user NAME`), and it has no HTTP route for it. The app does not
invent one.

**What the app needs from the server (PR #16 thread to decide):**

- `GET /api/v1/policy`, signed-in user only, read-only. It returns what the policy does for that
  user in plain words (for example, quiet hours, what asks for approval, what is denied), and no
  owner-only fields. Shape to be documented in `docs/API.md` first.
- Until then, the app shows nothing for policy.

**Related:** `GET /status` has no server version field, so the "Report a problem" text says the
server version was not reported. A `version` string in `/status` would fill that in.
