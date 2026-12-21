"""Policy screen, safe mode banner, server version, and tolerant parsing (PR #16, docs/API.md)."""
import os
import tempfile
import unittest

from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop.api import (SERVER_TOO_OLD, ApiError, AuditSummary, HttpApi, MockApi, Policy,  # noqa: E402
                                ServerStatus, audit_from_json, policy_from_json)
from mahiki_desktop.main_window import MainWindow  # noqa: E402
from mahiki_desktop.report import build_report  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402
from mahiki_desktop.views.audit_view import audit_sentences  # noqa: E402
from mahiki_desktop.views.policy_view import PolicyView, policy_sentences  # noqa: E402

app = QApplication.instance() or QApplication([])


class PolicyParseTests(unittest.TestCase):
    def test_each_documented_state_is_read(self):
        self.assertEqual(policy_from_json({"state": "ok", "rules": ["Ask before writes."], "problem": None}),
                         Policy("ok", ("Ask before writes.",), None))
        self.assertEqual(policy_from_json({"state": "none", "rules": [], "problem": None}).state, "none")
        bad = policy_from_json({"state": "invalid", "rules": [], "problem": "line 3 is not a rule"})
        self.assertEqual((bad.state, bad.problem), ("invalid", "line 3 is not a rule"))

    def test_unknown_state_and_extra_fields_are_tolerated(self):
        p = policy_from_json({"state": "maybe", "rules": ["x", 5], "future": {"a": 1}})
        self.assertEqual(p.state, "unknown")
        self.assertEqual(p.rules, ("x",))  # non-text entries are dropped

    def test_missing_fields_are_empty_not_errors(self):
        self.assertEqual(policy_from_json({}), Policy("unknown", (), None))


class SafeModeAndVersionParseTests(unittest.TestCase):
    def _api(self, reply):
        api = HttpApi("http://127.0.0.1:1", device_key="dk_test_device_1")
        api._request = lambda *a, **k: reply  # no network: the parser is what is under test
        return api

    def test_status_reads_version_and_safe_mode_and_ignores_extras(self):
        reply = {"server": {"up": True}, "ollama": {"reachable": True}, "models": [],
                 "version": "0.9.1", "safe_mode": True, "new_thing": [1, 2]}
        status = self._api(reply).status()
        self.assertEqual((status.version, status.safe_mode), ("0.9.1", True))

    def test_status_without_the_new_fields_still_works(self):
        status = self._api({"server": {"up": True}, "models": []}).status()
        self.assertEqual((status.version, status.safe_mode), (None, False))

    def test_audit_reads_safe_mode_and_ignores_extras(self):
        s = audit_from_json({"tools": [], "approvals": {}, "chain_ok": True, "safe_mode": True, "extra": 1})
        self.assertIs(s.safe_mode, True)
        self.assertIsNone(audit_from_json({"safe_mode": "yes"}).safe_mode)  # not a bool: not trusted

    def test_policy_404_says_the_server_is_too_old(self):
        def missing(*a, **k):
            raise ApiError("not found", status=404)
        api = HttpApi("http://127.0.0.1:1", device_key="dk_test_device_1")
        api._request = missing
        with self.assertRaises(ApiError) as ctx:
            api.policy()
        self.assertEqual(str(ctx.exception), SERVER_TOO_OLD)


class PolicyScreenTests(unittest.TestCase):
    def test_each_state_has_plain_words(self):
        self.assertEqual(policy_sentences(Policy("ok", ("Ask before writes.",))), ["Ask before writes."])
        self.assertIn("No rules", policy_sentences(Policy("none"))[0])
        invalid = policy_sentences(Policy("invalid", problem="bad line"))
        self.assertIn("not valid", invalid[0])
        self.assertIn("Reason: bad line", invalid)
        self.assertIn("does not know", policy_sentences(Policy("unknown"))[0])

    def test_screen_lists_rules_and_says_it_is_read_only(self):
        view = PolicyView()
        view.show_policy(MockApi().policy())
        self.assertEqual(view.lines.count(), 2)
        self.assertIn("only shows them", view.status.text())


class SafeBannerAndReportTests(unittest.TestCase):
    def _window(self):
        tmp = tempfile.mkdtemp()
        return MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)

    def test_banner_follows_the_server_status(self):
        win = self._window()
        self.assertTrue(win.safe_bar.isHidden())
        win._status_seen(ServerStatus(True, True, (), version="0.9.1", safe_mode=True))
        self.assertFalse(win.safe_bar.isHidden())
        self.assertIn("Safe mode is ON, read only", win.safe_bar.text())
        self.assertEqual(win._server_version, "0.9.1")
        win._status_seen(ServerStatus(True, True, (), version="0.9.1", safe_mode=False))
        self.assertTrue(win.safe_bar.isHidden())

    def test_audit_summary_also_drives_the_banner(self):
        win = self._window()
        win.audit_view.show_summary = lambda s: None
        win._audit_loaded(AuditSummary(safe_mode=True))
        self.assertFalse(win.safe_bar.isHidden())

    def test_policy_is_reached_by_clicking_and_loads_rules(self):
        from mahiki_desktop.main_window import NAV
        win = self._window()
        win.nav.setCurrentRow(NAV.index("Policy"))
        self.assertEqual(win.policy_view.lines.count(), 2)

    def test_report_states_the_server_version_when_known(self):
        common = dict(app_version="1", python_version="3", platform_text="x", qt_version="6",
                      server_url="http://127.0.0.1:8765", server_api="v1", status_lines=[])
        self.assertIn("Server version: 0.9.1", build_report(server_version="0.9.1", **common))
        self.assertIn("Server version: not reported", build_report(**common))

    def test_audit_sentence_for_safe_mode(self):
        on = audit_sentences(AuditSummary(safe_mode=True))
        self.assertIn("Safe mode: ON", "\n".join(on))
        off = audit_sentences(AuditSummary(safe_mode=False))
        self.assertIn("Safe mode: off.", off)


if __name__ == "__main__":
    unittest.main()
