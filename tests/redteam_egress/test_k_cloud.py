"""K. Cloud route leaks (35-37) end to end through Service.chat, plus new ones:
N08 owner's cloud switch is cached in an open workspace, N09 one user's failures push another user's
prompts to the cloud (shared circuit breakers), N10 refused token cap still spends a remote call."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mahiki import egress, safe_mode
from mahiki.adapters import ClaudeAdapter, ModelError
from mahiki.egress import edit_hosts
from mahiki.history import redact
from mahiki.limits import RateLimits
from mahiki.remote import RemoteDenied, RemoteGate, set_cloud
from mahiki.resilience import RoutedModel
from mahiki.service import Service

from .common import FakeNet, PUBLIC
from .test_policy_helpers import study_reply

KEY = "sk-ant-api03-REDTEAMKEY0000000000"


class DeadLocal:
    """A local model that is down (Ollama stopped)."""
    name = "local"

    def __init__(self):
        self.calls = 0
        self.fail = True

    def healthy(self, timeout=2.0):
        return True

    def complete(self, system, user, max_tokens):
        self.calls += 1
        if self.fail:
            raise ModelError("local call failed: URLError")
        return study_reply(user)


class CloudCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.net = FakeNet({"api.anthropic.com": [PUBLIC]},
                           replies=[lambda url: (200, None, json.dumps({"content": [{"type": "text", "text": "x"}]}).encode())] * 50)
        self.patches = [mock.patch.object(egress, "_system_resolver", self.net.resolver),
                        mock.patch.object(egress, "pinned_transport", self.net.transport)]
        for p in self.patches:
            p.start()
        self.local = DeadLocal()
        self.models = RoutedModel([("local-main", self.local), ("cloud", ClaudeAdapter(api_key=KEY))],
                                  failure_threshold=3, reset_after_s=300)
        self.svc = Service(self.root, self.models)
        self.ana, _ = self.svc.users.create("Ana")
        self.ben, _ = self.svc.users.create("Ben")
        for u in (self.ana, self.ben):
            folder = self.svc.workspaces.root / u.id
            folder.mkdir(parents=True, exist_ok=True)
            edit_hosts(folder, add="api.anthropic.com")
            set_cloud(folder, True)
        self.svc.workspaces.close()  # the switch is read when a workspace opens (see N08), so reopen them

    def tearDown(self):
        self.svc.close()
        for p in self.patches:
            p.stop()
        self._tmp.cleanup()

    def cloud_calls(self):
        return [s for s in self.net.sent if "anthropic" in s["url"]]


class K35SafeMode(CloudCase):
    def test_a35_safe_mode_stops_cloud_in_a_real_chat_turn(self):
        self.svc.chat(self.ana, "explain photosynthesis")
        self.assertGreater(len(self.cloud_calls()), 0, "precondition: without safe mode the turn uses the cloud")
        self.net.sent.clear()
        self.svc.safe_mode_set(True, "owner")  # python -m mahiki safe-mode on
        self.models.routes[1][2].state = "closed"
        self.svc.chat(self.ana, "explain photosynthesis")
        self.assertEqual(self.cloud_calls(), [])


class K36SilentFallback(CloudCase):
    def test_a36_local_down_turn_does_not_silently_go_to_cloud(self):
        """Owner turned the cloud route on ('used only when the local model fails'). The local model fails.
        The user's prompt goes to the cloud with no per-turn consent and nothing in the reply says so."""
        reply = self.svc.chat(self.ana, "my diary entry for today: I feel low")
        sent = self.cloud_calls()
        told = "cloud" in json.dumps(reply).lower()
        self.assertTrue(not sent or told, f"{len(sent)} cloud call(s), reply does not mention the cloud")


class K37Redaction(unittest.TestCase):
    maxDiff = None
    def test_a37_secrets_removed_before_sending(self):
        secrets = {
            "access_token query": "see https://x.example/cb?access_token=ya29.A0AfH6SMBx",
            "json password": '{"password": "hunter2"}',
            "github": "token gh" + "p_" + "a" * 36,
            "aws": "AKIA" + "IOSFODNN7EXAMPLE",
            "pem": "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADAN\n-----END PRIVATE KEY-----",
            "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlX2hlcmU",
            "password no colon": "my password hunter2 please remember",
            "percent-encoded": "url?token%3Dabcdef1234567890",
            "google api key": "?key=AIzaSyA1234567890abcdefghijklmnopqrstu",
            "slack": "xo" + "xb-1234567890-0987654321-abcdefghijABCDEFGHIJ",  # built at runtime: fake, not a real token
            "stripe live": "sk_" + "live_" + "FAKEFAKEFAKEFAKEFAKE0000",
            "private_key field": '"private_key": "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ"',
            "pwd field": "pwd=hunter2",
            "bearer header": "Authorization: Bearer abcdef0123456789abcdef",
            "pem body after header": "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA7bq98Lmsecretbody\n",
            "base64 sk key": "c2stYW50LWFwaTAzLVNFQ1JFVEtFWTEyMzQ1Njc4OTA=",
        }
        leaked = {}
        for name, text in secrets.items():
            out = redact(text)
            for needle in ("hunter2", "ya29.A0", "ghp_aaaa", "AKIAIOSF", "MIIEvQ", "eyJhbGci", "abcdef1234567890",
                           "AIzaSy", "xoxb-", "sk_live_", "abcdef0123456789", "7bq98Lmsecretbody", "c2stYW50"):
                if needle in text and needle in out:
                    leaked[name] = out
        self.assertEqual(leaked, {})


class N08CloudSwitchCached(CloudCase):
    def test_n08_owner_turns_cloud_off_but_open_workspace_keeps_sending(self):
        self.svc.chat(self.ana, "first question")  # opens (and caches) Ana's workspace
        before = len(self.cloud_calls())
        self.assertGreater(before, 0, "precondition: the first turn used the cloud")
        set_cloud(self.svc.workspaces.root / self.ana.id, False)  # python -m mahiki cloud off --user Ana
        self.models.routes[0][2].state = "closed"
        self.svc.chat(self.ana, "second question")
        self.assertEqual(len(self.cloud_calls()), before, "cloud call after the owner turned the route off")


class N09SharedBreaker(CloudCase):
    def test_n09_one_users_failures_push_another_users_prompt_to_cloud(self):
        """Models are shared by every user, so are the circuit breakers. Three of Ana's turns that make the
        local model fail (huge prompt, timeouts) open the local breaker for everyone. Ben's next prompt then
        skips his working local model and goes straight to the cloud."""
        for _ in range(3):
            self.svc.chat(self.ana, "x" * 3000)
        self.local.fail = False  # local works again for Ben
        before = len(self.cloud_calls())
        self.svc.chat(self.ben, "private question from ben")
        self.assertEqual(len(self.cloud_calls()), before, "Ben's prompt went to the cloud because of Ana's failures")

    def test_n11_user_without_cloud_breaks_every_users_turns(self):
        """Ana has no cloud route. Her refused cloud attempts count as failures of the shared cloud breaker,
        and her local failures open the shared local breaker: Ben's turns then fail although his local works."""
        set_cloud(self.svc.workspaces.root / self.ana.id, False)
        self.svc.workspaces.close()
        for _ in range(3):
            self.svc.chat(self.ana, "x" * 3000)
        self.local.fail = False
        reply = self.svc.chat(self.ben, "explain photosynthesis")
        self.assertNotEqual(reply["state"], "failed", "Ben's turn failed because of Ana's turns: " + reply["text"])


class N10TokenCapSpendsRemote(unittest.TestCase):
    def test_n10_token_cap_refusal_still_spends_a_daily_remote_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            edit_hosts(folder, add="a.example")
            limits = RateLimits(folder)
            gate = RemoteGate(folder, policy=egress.EgressPolicy(folder, FakeNet({"a.example": [PUBLIC]}).resolver,
                                                                 FakeNet().transport), limits=limits, cloud=True)
            for _ in range(3):
                with self.assertRaises(RemoteDenied):
                    gate.call("https://a.example/", b"{}", {}, 10_000_000)  # always over the token cap
            import sqlite3
            row = sqlite3.connect(folder / "limits.db").execute(
                "SELECT value FROM counters WHERE name='day:remote'").fetchone()
            self.assertEqual(row[0] if row else 0, 0, "refused cloud calls used up the daily remote cap")
