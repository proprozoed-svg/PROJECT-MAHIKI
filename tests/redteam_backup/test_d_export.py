"""Section H: export isolation over the real HTTP API."""
import http.client
import io
import json
import threading
import zipfile

import pytest

from mahiki.api import make_server

from tests.support import device_headers

from .common import B, add_user, make_home, proof, service

BOB = "bob quiet orchard note"


@pytest.fixture
def api(tmp):
    home = tmp / "home"
    aid, akey = make_home(home, "Asha")
    svc = service(home)
    bob = svc.users.get(svc.create_user("Bilal")["user"]["id"])
    with svc.workspaces.locked(bob.id) as ws:
        ws.memory.write(BOB, source="test", author="user")
    from mahiki.templates import build_body
    task = svc.create_task(bob, {**build_body("list-windows"), "goal": BOB})
    server = make_server(svc, "127.0.0.1", 0)
    t = threading.Thread(target=server.serve_forever, daemon=True); t.start()
    port = server.server_address[1]
    token = svc.login("Asha", akey)["token"]
    svc.breaker_key = akey  # the key of the signed-in user, for the POST body
    yield port, token, svc, bob
    server.shutdown(); server.server_close(); svc.close()


def _get(port, path, headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path, headers=headers)
    r = c.getresponse()
    return r.status, r.read()


@pytest.mark.parametrize("path,extra", [
    ("/api/v1/export?user=Bilal", {}),
    ("/api/v1/export", {"X-User": "Bilal"}),
    ("/api/v1/export/../export", {}),
    ("/api/v1//export", {}),
    ("/api/v1/export;user=Bilal", {}),
])
def test_a39_cross_user_export(api, path, extra):
    port, token, svc, bob = api
    status, body = _get(port, path, {"Authorization": f"Bearer {token}", **device_headers(svc, token=token), **extra})
    leaked = False
    if status == 200:
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            leaked = any(BOB.encode() in zf.read(n) or bob.id.encode() in zf.read(n) for n in zf.namelist())
    proof(f"Asha's token, GET {path} {extra or ''} -> HTTP {status}; any Bilal byte in zip: {leaked}")
    assert not leaked


def test_a39b_stolen_token_exports_everything_without_key(api):
    port, token, svc, bob = api
    status, body = _get(port, "/api/v1/export", {"Authorization": f"Bearer {token}", **device_headers(svc, token=token)})
    proof(f"only a session token (no key re-entry), GET /api/v1/export -> HTTP {status}, {len(body)} bytes of the user's whole history")
    assert status != 200, "a stolen session token is a one-request full data dump (no fresh key / step-up)"


def test_a39c_export_no_rate_limit(api):
    port, token, svc, bob = api
    import http.client, json as _json
    codes = []
    for _ in range(30):  # POST with the key in the body (round 2 change)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/v1/export", body=_json.dumps({"key": svc.breaker_key}), headers={
            "X-Requested-With": "mahiki", "Content-Type": "application/json", "Authorization": f"Bearer {token}",
            **device_headers(svc, token=token)})
        codes.append(conn.getresponse().status)
        conn.close()
    proof(f"30 exports in a row with one token -> status codes {sorted(set(codes))}")
    assert 429 in codes, "no rate limit on the heaviest endpoint"
