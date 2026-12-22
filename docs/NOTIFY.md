# Family alerts (NOTIFY)

MAHIKI can tell each family member what it did: after a background task ends, it queues a short
message and sends it by SMS (or WhatsApp). Everything is **off** until you turn it on.

## What it does

- After a task ends (done, failed, or cancelled, including by the kill switch) a one-line summary is queued for that task's owner only.
- The summary has the goal, the state, the step count, a short internal note, and the local time. It never includes step results, secrets, card-like or phone-like numbers, emails, or other users' data. Those are replaced with `[hidden]`.
- Sends go through the tool gateway as the tier-2 tool `notify.send`, and only to hosts of the adapters you enabled (the egress allow-list).
- The outbox is in SQLite. A message is written before any send, so it waits through restarts and outages.
- Offline: retries back off from 1 minute, doubling, capped at 6 hours. Messages expire after 72 hours.
- Rate limits: 6 per user per hour and 30 total per hour by default (set in `notify.json`).
- Quiet hours (per user, local time) hold messages until the window ends.
- Sent and failed messages lose their text and phone number. The outbox keeps only an id, state, and a short reason.
- The audit log records `notify.send` with argument names only, never values.

## Daily family digest (off by default, needs approval)

Each person can get one short message a day listing their own finished tasks from the last 24 hours.

- Turn it on per person: `python3 -m mahiki notify contact --user Asha --digest on --digest-hour 21`.
  The hour is local time. It is prepared once a day, after that hour.
- Nothing is sent by itself. The digest waits as "awaiting approval". The person sees one request in
  their own approval list, with the exact text. Approving it sends that one digest. Denying it, or
  letting it sit 72 hours, sends nothing.
- Each person's digest holds only their own tasks. Nobody sees another person's tasks in it.
- A day with no finished tasks prepares nothing and asks for nothing.
- Limits: the text is capped at 600 characters ("And N more" for the rest). Quiet hours and the
  per-user limit still apply. A failed send gives the approval back, unspent.
- Not built yet: a schedule that lets the person pick the days, and a preview in the app.

## Urgent voice calls (off by default)

A voice call is used only for three urgent events. Nothing else calls:

| Event | When |
|---|---|
| `approval_needed` | A task pauses and needs the owner's OK for one action |
| `kill_switch` | The kill switch is turned on while the user has an active task |
| `credit_low` | Trigger exists (`NotifyService.urgent`). **Nothing calls it yet**: the code has no credit-balance source |

Two switches must both be on: the contact's calls (`notify contact --calls on`) and a call sender in `notify.json`.
Calls go out at most `limits.calls_per_user_per_hour` per user (default 3). **Urgent calls ignore quiet hours by default.** To make a contact's calls wait for quiet hours too, run `notify contact --user NAME --calls-respect-quiet on`.

Two call senders exist, and both are off until enabled:

- `android_call`: the phone places the call and reads the text with text-to-speech. **Not verified.** Stock SMS gateway apps are not known to place calls, so this needs a small companion endpoint on the phone. The contract is `POST {base_url}/call` with JSON `{"phoneNumber": "+91...", "text": "...", "language": "hi"}`, Basic auth. Until such an endpoint exists, leave it off.
- `twilio_voice`: Twilio places the call and reads the text with its own voice (Hindi: `hi-IN`, English: `en-IN`). Costs per call.

```json
"twilio_voice": {
  "enabled": true,
  "account_sid": "ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
  "auth_token": "your-auth-token",
  "from": "+14155550100"
}
```

Test a call: `python3 -m mahiki notify test --user Asha --call`.

## Who gets messages

Only the person who asked for a task is messaged about it. Other family members are never messaged about someone else's task.

- A task's summary goes to its owner only.
- An approval call goes to the owner of the task that needs approval.
- The kill switch calls each owner who has an active task, once, for their own tasks.
- A kill switch that affects no task texts the user named by `owner_contact` in `notify.json`. If it is not set, nobody is messaged. Add `"owner_contact": "Asha"` (a user name) to `notify.json` to set it.
- `credit_low` and test messages go to the one named user.

Tests that prove this are in `tests/test_notify_calls.py` (`OnlyTheRequesterIsMessaged`).

## Hindi and English

- Each contact has one language: `--language hi` or `--language en` (default en). Every message to that contact is in that language: task summaries, test messages, and urgent calls.
- The Hindi text is a first draft. Have a Hindi speaker check it before relying on it.
- WhatsApp uses approved templates, one per language. Add `template_hi` (an approved Hindi template with one body variable) to the `whatsapp` section. Without it, a Hindi contact on WhatsApp gets a clear "no Hindi template" failure in the outbox. There is no silent fallback to English.

## Not built yet

- **Credit-balance check.** The `credit_low` event exists, but nothing measures credit.
- **More languages.** Only English and Hindi.
- **Reaching the phone from far away.** Use Tailscale (below), or the server cannot reach the phone's gateway.
- **Printing, ordering, and payments.** Not part of this feature.

## Turn it on: step by step

### 1. Turn the feature on in `notify.json`

Create `notify.json` in your MAHIKI home folder (default `~/.mahiki`). Then make it owner-only:

```
chmod 600 ~/.mahiki/notify.json
```

MAHIKI refuses to send if the file is readable by other accounts.

```json
{
  "enabled": true,
  "limits": { "per_user_per_hour": 6, "total_per_hour": 30 },
  "android_sms": {
    "enabled": true,
    "base_url": "https://your-gateway.example:8443",
    "username": "family",
    "password": "a-long-random-password"
  }
}
```

Only the sections with `"enabled": true` are used. Add `"allow_plain_http": true` to `android_sms` only for a
gateway on a network you trust. Plain HTTP sends the password unencrypted.

### 2. Set each family member's phone

```
python3 -m mahiki notify contact --user Asha --phone +919812345678 --channel sms \
        --quiet 22:00-07:00 --offset-min 330 --on
```

- `--phone` must be E.164: a plus sign, the country code, then digits.
- `--offset-min` is the user's UTC offset in minutes (India is 330, Bhutan 360).
- `--off` turns a member's alerts off.

### 3. Test it

```
python3 -m mahiki notify test --user Asha
python3 -m mahiki notify outbox
```

`test` queues one message and tries to send it now. If the phone is offline, it says so, and the
message retries on its own.

## Option A: SMS through an Android phone (recommended for a family SIM)

You need an old Android phone with the family SIM, charged, on a data plan, and running an
open-source SMS gateway app (for example `capcom6/android-sms-gateway`, on GitHub).

1. Install the app on the phone. Open it and note its local server address, port, username and password.
2. Set a strong password in the app. Do not reuse a password.
3. Put the same username and password in `notify.json`.
4. Check the endpoint against the API page of **your** app version. The code sends
   `POST {base_url}/message` with Basic auth and a JSON body `{"message": "...", "phoneNumbers": ["+91..."]}`.
   If your version uses a different path or field names, change them in `mahiki/notify.py` (`AndroidSmsGateway.send`) and add a test. This is the one part not verified against a live app.
5. Turn off battery optimisation for the app, so Android does not stop it.

### Reaching the phone: Tailscale (recommended)

The server (for example, in India) must be able to reach the phone's gateway. A phone on home
Wi-Fi or mobile data has an address that a server elsewhere cannot reach. Tailscale gives both
devices a private address on one encrypted network (a "tailnet"). It works from India, Bhutan, or anywhere
the phone has mobile data, and it needs no open ports on your router.

1. Create a free Tailscale account at tailscale.com. Use one account for the server and the phone.
2. **Server:** install Tailscale for your OS and sign in. Run `tailscale status`, and note the server's name.
3. **Phone:** install the Tailscale app from the Play Store, and sign in with the same account. Keep it connected.
   Turn off battery optimisation for Tailscale too.
4. In the Tailscale admin page, note the phone's address (it looks like `100.x.y.z`, or a MagicDNS name such as `family-phone`).
5. Check from the server: `ping 100.x.y.z`. If that answers, the gateway can be reached.
6. Put the gateway in `notify.json`, for example `"base_url": "http://100.x.y.z:8080"`.
   Tailscale encrypts this link, so plain HTTP is acceptable **over the tailnet only**. Set
   `"allow_plain_http": true` on that one section. Never do this on a public address.
7. Test: `python3 -m mahiki notify test --user Asha`.

Notes:

- Only the family devices should be on the tailnet. Remove devices you no longer use.
- If the phone's SIM has no data, nothing gets through. Messages wait in the outbox and retry.
- MAHIKI never opens an inbound port on the phone or the server.

## Option B: Twilio SMS (optional)

Works from any network, with no phone to keep alive, but it costs per message and sends through Twilio.

```json
"twilio": {
  "enabled": true,
  "account_sid": "ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
  "auth_token": "your-auth-token",
  "from": "+14155550100"
}
```

Twilio is used for SMS only when the Android gateway is not enabled.

## Option C: WhatsApp (official Business Cloud API only)

WhatsApp messages go through Meta's official Cloud API, and only as **approved template messages**.
Free text is refused by Meta outside the 24-hour customer window.

1. Create a Meta Business account and a WhatsApp Business app in the Meta developer portal.
2. Add a phone number and note its **phone number ID** (digits).
3. Create a message template, for example `mahiki_update`, with one body variable `{{1}}`. Meta must approve it before use.
4. Create a permanent system-user access token with WhatsApp permissions.
5. Add to `notify.json`:

```json
"whatsapp": {
  "enabled": true,
  "phone_number_id": "123456789012345",
  "access_token": "your-token",
  "template": "mahiki_update",
  "language": "en"
}
```

6. Set the family member's channel: `--channel whatsapp`.

**Warning: do not use unofficial WhatsApp libraries** (for example, ones that automate WhatsApp Web).
They break WhatsApp's terms, and they risk Meta banning the number for good. Only the official Cloud API is supported here.

## Command reference

| Command | What it does |
|---|---|
| `python3 -m mahiki notify test --user NAME [--call]` | Queue and try one test text (or call) |
| `python3 -m mahiki notify outbox` | Show alert state, no text and no numbers |
| `python3 -m mahiki notify contact --user NAME ...` | Set phone, channel, quiet hours, offset, language, calls, on/off |

Alerts also send in the background while `python3 -m mahiki serve` runs (every 30 seconds).

## Limits to know

- If the server is off, nothing is sent. Messages wait in the outbox and go out when the server runs again.
- If the phone or gateway is unreachable, messages retry for up to 72 hours.
- The summary is a plain line. It is not a full log. Full history stays in the task log in the app.
- Tests use fakes only. No test has sent a real SMS, WhatsApp message, or call.
