"""The one window. Starts on sign-in, then shows the navigation and five screens."""
from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QHBoxLayout, QListWidget, QListWidgetItem, QMainWindow, QStackedWidget,
                               QWidget)

from .api import SESSION_ENDED, HttpApi, MahikiApi, MockApi, Settings
from .store import load_settings, save_settings, save_user
from .tasks import ThreadRunner
from .views.approvals_view import ApprovalsView
from .views.chat import ChatView
from .views.memory_view import MemoryView
from .views.plan_view import PlanView
from .views.settings_view import SettingsView
from .views.sign_in import SignInView

NAV = ("Chat", "Plan", "Memory", "Approvals", "Settings")
POLL_MS = 5000


def build_api(settings: Settings, mock: bool) -> MahikiApi:
    if mock:
        return MockApi()
    return HttpApi(settings.server_url, settings.user_name)


class MainWindow(QMainWindow):
    def __init__(self, qs: QSettings, runner=None, mock: bool = False) -> None:
        super().__init__()
        self.setWindowTitle("Mahiki")
        self.resize(1100, 720)
        self.setMinimumSize(760, 520)  # fits a 13-inch laptop with room to spare
        self.qs = qs
        self.mock = mock
        self.runner = runner or ThreadRunner()
        self.settings = load_settings(qs)
        self.api = build_api(self.settings, mock)
        self._mock_api = self.api if mock else None

        self.sign_in = SignInView()
        self.chat = ChatView()
        self.plan = PlanView()
        self.memory = MemoryView()
        self.approvals = ApprovalsView()
        self.settings_view = SettingsView()

        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setAccessibleName("Sections")
        for name in NAV:
            self.nav.addItem(QListWidgetItem(name))
        self.nav.currentRowChanged.connect(self._show_section)

        self.sections = QStackedWidget()
        for widget in (self.chat, self.plan, self.memory, self.approvals, self.settings_view):
            self.sections.addWidget(widget)
        main = QWidget()
        row = QHBoxLayout(main)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.nav)
        row.addWidget(self.sections, 1)

        self.root = QStackedWidget()
        self.root.addWidget(self.sign_in)
        self.root.addWidget(main)
        self.setCentralWidget(self.root)
        self.statusBar().showMessage("Ready")

        self.sign_in.signed_in.connect(self._signed_in)
        self.chat.send.connect(self._send_chat)
        self.memory.forget_requested.connect(self._forget)
        self.approvals.decided.connect(self._decide)
        self.settings_view.saved.connect(self._save_settings)
        self.settings_view.sign_out.connect(self._sign_out)
        self.settings_view.rules_saved.connect(self._save_rules)

        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.refresh_approvals)

        self._add_shortcuts()
        # Always start on sign-in: the key is never saved, so a saved name alone cannot log in.
        self.sign_in.prefill(self.settings.user_name)
        self.root.setCurrentIndex(0)

    # --- navigation -------------------------------------------------------
    def _add_shortcuts(self) -> None:
        for i in range(len(NAV)):
            act = QAction(self)
            act.setShortcut(QKeySequence(f"Ctrl+{i + 1}"))
            act.triggered.connect(lambda _=False, row=i: self.nav.setCurrentRow(row))
            self.addAction(act)

    def _show_section(self, row: int) -> None:
        if row < 0:
            return
        self.sections.setCurrentIndex(row)
        if NAV[row] == "Memory":
            self.refresh_memory()
        elif NAV[row] == "Approvals":
            self.refresh_approvals()
        elif NAV[row] == "Settings":
            self.settings_view.load(self.settings)
            self.runner.submit(self.api.get_rules, self.settings_view.show_rules, self._failed("Rules"))

    def _enter_app(self) -> None:
        self.root.setCurrentIndex(1)
        self.nav.setCurrentRow(0)
        self.settings_view.user.setText(self.settings.user_name)
        self.timer.start()
        self.refresh_approvals()

    # --- sign in and settings --------------------------------------------
    def _signed_in(self, name: str, key: str) -> None:
        self.statusBar().showMessage("Signing in...")
        self.sign_in.set_busy(True)
        self.runner.submit(lambda: self.api.login(name, key),
                           lambda ok: self._login_done(name, ok),
                           self._login_failed)

    def _login_done(self, name: str, ok: bool) -> None:
        self.sign_in.set_busy(False)
        if not ok:
            self.sign_in.show_error("That name and key do not match. Check the key and try again.")
            self.statusBar().showMessage("Sign-in refused", 5000)
            return
        save_user(self.qs, name)  # the name only; the key is never saved
        self.settings.user_name = name
        self.statusBar().showMessage("Signed in", 3000)
        self._enter_app()

    def _login_failed(self, message: str) -> None:
        self.sign_in.set_busy(False)
        self.sign_in.show_error(f"Could not sign in: {message}")
        self.statusBar().showMessage("Sign-in failed", 5000)

    def _sign_out(self) -> None:
        save_user(self.qs, "")
        self.settings.user_name = ""
        self.timer.stop()
        self.api = build_api(self.settings, self.mock)  # drops the in-memory login token
        self.sign_in.prefill("")
        self.root.setCurrentIndex(0)

    def _save_settings(self, new: Settings) -> None:
        new.user_name = self.settings.user_name
        self.settings = new
        save_settings(self.qs, new)
        if not self.mock:
            self.api = build_api(new, False)  # a new server address needs a new login
        self.statusBar().showMessage("Settings saved", 4000)

    # --- chat, plan, approvals, memory ----------------------------------
    def _send_chat(self, text: str) -> None:
        self.chat.set_busy(True)
        self.statusBar().showMessage("Mahiki is working...")
        self.runner.submit(lambda: self.api.chat(text), self._chat_done, self._failed("Chat"))

    def _chat_done(self, reply) -> None:
        self.chat.set_busy(False)
        detail = " · ".join(reply.checks) if reply.checks else ""
        who = reply.specialist.capitalize() if reply.specialist else "Mahiki"
        self.chat.add_message(who, reply.text or "(no text)", detail)
        self.statusBar().showMessage("Ready", 3000)
        if reply.task_id:
            self.runner.submit(lambda: self.api.plan(reply.task_id),
                               lambda steps: self.plan.show_steps(steps, reply.task_id),
                               self._failed("Plan"))
        self.refresh_approvals()

    def refresh_approvals(self) -> None:
        self.runner.submit(self.api.pending, self._approvals_loaded, self._failed("Approvals"))

    def _approvals_loaded(self, items) -> None:
        self.approvals.show_pending(items)
        self.nav.item(NAV.index("Approvals")).setText(f"Approvals ({len(items)})" if items else "Approvals")

    def _decide(self, approval_id: int, approve: bool) -> None:
        self.runner.submit(lambda: self.api.decide(approval_id, approve),
                           lambda ok: self._decided(ok, approve),
                           self._failed("Decision"))

    def _decided(self, ok: bool, approve: bool) -> None:
        if ok:
            self.statusBar().showMessage("Approved" if approve else "Denied", 3000)
        self.refresh_approvals()

    def _save_rules(self, text: str) -> None:
        self.runner.submit(lambda: self.api.set_rules(text),
                           lambda _: self.statusBar().showMessage("Rules saved", 3000),
                           lambda message: self.settings_view.show_error(f"Rules not saved: {message}"))

    def refresh_memory(self) -> None:
        self.runner.submit(self.api.facts, self.memory.show_facts, self._failed("Memory"))

    def _forget(self, fact_id: int) -> None:
        self.runner.submit(lambda: self.api.forget(fact_id),
                           lambda ok: self.refresh_memory() if ok else self.statusBar().showMessage(
                               "That fact was already gone", 4000),
                           self._failed("Forget"))

    def _failed(self, what: str):
        def show(message: str) -> None:
            self.chat.set_busy(False)
            if message == SESSION_ENDED and self.root.currentIndex() == 1:
                self.sign_in.show_error(message)
                self._sign_out()
                return
            self.statusBar().showMessage(f"{what} failed: {message}", 8000)
        return show
