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

## Not built yet

- **Phone calls.** Only text messages (SMS and WhatsApp template messages) are built.
- **Languages.** Only English text. A contact with another language is refused.
- **Mobile-data reachability.** The server must be able to reach the phone's gateway app. See "Reaching the phone" below.
- **Printing, ordering, and payments.** Not part of this change.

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

### Reaching the phone

The server (for example, in India) must be able to reach the phone's gateway. A phone on home Wi-Fi
has a private address that a server elsewhere cannot reach. Good options:

- A VPN mesh such as Tailscale on the phone and the server. The gateway then has a private address that the server can reach. This works from anywhere, including Bhutan.
- The gateway app's own cloud mode, if your version offers one. Check it carefully.

MAHIKI never opens an inbound port on the phone or the server.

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
| `python3 -m mahiki notify test --user NAME` | Queue and try one test message |
| `python3 -m mahiki notify outbox` | Show alert state, no text and no numbers |
| `python3 -m mahiki notify contact --user NAME ...` | Set phone, channel, quiet hours, offset, on/off |

Alerts also send in the background while `python3 -m mahiki serve` runs (every 30 seconds).

## Limits to know

- If the server is off, nothing is sent. Messages wait in the outbox and go out when the server runs again.
- If the phone or gateway is unreachable, messages retry for up to 72 hours.
- The summary is a plain line. It is not a full log. Full history stays in the task log in the app.
- Tests use fakes only. No test has sent a real SMS or WhatsApp message.
