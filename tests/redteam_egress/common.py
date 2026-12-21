"""Shared fakes for the egress red team. Nothing here touches the real internet."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mahiki.egress import EgressPolicy, edit_hosts

PUBLIC = "93.184.216.34"
PUBLIC2 = "93.184.216.35"


class FakeNet:
    """A fake resolver (plan: host -> list of answers, or a callable) and a fake transport that records
    every request (url, method, body, headers, pin) and plays back scripted replies."""

    def __init__(self, plan=None, replies=None):
        self.plan = dict(plan or {})
        self.replies = list(replies or [])
        self.lookups: list[str] = []
        self.sent: list[dict] = []

    def resolver(self, host):
        self.lookups.append(host)
        answer = self.plan.get(host)
        if answer is None:
            raise OSError("no such host")
        return answer(host) if callable(answer) else list(answer)

    def transport(self, url, method, body, limit, pin_ip=None, headers=None):
        self.sent.append({"url": url, "method": method, "body": body, "headers": dict(headers or {}), "pin": pin_ip})
        if self.replies:
            reply = self.replies.pop(0)
            return reply(url) if callable(reply) else reply
        return 200, None, b'{"ok": true}'


class EgressCase(unittest.TestCase):
    """A temp user folder with an allow-list and a FakeNet-backed EgressPolicy."""

    hosts: tuple[str, ...] = ("a.example", "b.example")
    plan: dict = {"a.example": [PUBLIC], "b.example": [PUBLIC2]}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        for h in self.hosts:
            edit_hosts(self.folder, add=h)
        self.net = FakeNet(self.plan)
        self.policy = EgressPolicy(self.folder, resolver=self.net.resolver, transport=self.net.transport)
        self.records: list[dict] = []

    def tearDown(self):
        self._tmp.cleanup()

    def fetch(self, **args):
        return self.policy.fetch(args, self.records.append)

    def dialled_hosts(self):
        from urllib.parse import urlsplit
        return [(urlsplit(s["url"]).hostname or "").rstrip(".") for s in self.net.sent]  # one trailing dot is the same name


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")
