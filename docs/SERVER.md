# Running the MAHIKI server

The server runs on the machine that holds the data. The desktop app connects to it.

## Quick start (this machine only)

```
python3 -m mahiki serve                     # http://127.0.0.1:8765/api/v1
```

Loopback (`127.0.0.1`, `localhost`, `::1`) needs nothing else.

## Another machine on the network

Use TLS. It is the default you should choose.

1. Make a certificate and key (once). This is a self-signed certificate, so each app needs to
   trust this one file:

   ```
   openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
     -keyout mahiki-key.pem -out mahiki-cert.pem \
     -subj "/CN=mahiki" -addext "subjectAltName=IP:192.168.1.20,DNS:mahiki.local"
   ```

   Put the server's real LAN address in `IP:` and its name in `DNS:`.

2. Start the server with both files:

   ```
   python3 -m mahiki serve --host 192.168.1.20 --tls-cert mahiki-cert.pem --tls-key mahiki-key.pem
   ```

   Or set `MAHIKI_TLS_CERT` and `MAHIKI_TLS_KEY` instead of the flags.

Give both `--tls-cert` and `--tls-key`, or neither. TLS 1.2 is the minimum.

## Plain HTTP on a network (not recommended)

Another address without TLS is refused, unless you say so:

```
python3 -m mahiki serve --host 192.168.1.20 --accept-plain-http
```

This prints a loud warning at startup. Anyone on that network can read passwords, keys and chat
text in transit. Only use it on a network you trust. The server writes a `server_started` line
to `auth.jsonl` with the reason, so the choice is on record.

## Binding rules

| Address | TLS given | `--accept-plain-http` | Result |
|---|---|---|---|
| loopback | no | no | starts, no warning |
| loopback | yes | no | starts, HTTPS |
| other | yes | no | starts, HTTPS |
| other | no | yes | starts, HTTP, loud warning |
| other | no | no | refused, exit code 2 |

A TLS file that does not exist refuses to start, with the path in the message.

## Creating users over HTTP

Off by default. To allow it, start the server with an admin key in the environment:

```
MAHIKI_ADMIN_KEY=<a long random string> python3 -m mahiki serve
```

A request to `POST /api/v1/users` then needs the header `X-Admin-Key` with that value. Without it,
every request gets the same `403`. The key must be at least 20 characters, or the server will not
start. Five wrong keys within 10 minutes from one address lock that address for 15 minutes. Other
addresses are not affected, and the right key always works.

To rotate the admin key, run `python3 -m mahiki rotate-admin-key` on the server machine. It prints a
new key once. The old key (stored or from `MAHIKI_ADMIN_KEY`) stops working at once, with no restart.
The stored key is kept as a SHA-256 digest in `admin.json` under `MAHIKI_HOME`, and the stored key
wins over the environment variable. Users can always be made on the machine with `adduser`.

## Limits

- Self-signed certificates only. Each app must be given the certificate file to trust.
- No client certificates, no certificate renewal, no HSTS.
- Login rate limits are per name, not per address (see README, NOT_BUILT).
- Not yet tested on a real phone or another computer on a home network.
