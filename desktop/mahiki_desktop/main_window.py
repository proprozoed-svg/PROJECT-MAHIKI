"""The one window. Starts on sign-in, then shows the navigation and five screens."""
from __future__ import annotations

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QInputDialog, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QStackedWidget, QStyle,
                               QLabel, QSystemTrayIcon, QVBoxLayout, QWidget)
from .text import plain_label

from .alerts import ApprovalWatch, Backoff, alert_text
from .api import (APPROVAL_CHANGED, DEVICE_NOT_PAIRED, LOCKED, SERVER_DOWN, SESSION_ENDED, ApiError, HttpApi,
                  MahikiApi, MockApi, Settings, action_hash, is_device_problem, speaker)
from .keystore import DeviceKeyStore
from .views.tasks_view import TasksView
from .health import (SERVER_FIX, FakeProbe, HttpProbe, OllamaState, Probe, chat_failure_notice, connection_report,
                     health_notice,
                     model_rows, server_notice)
from .health import Notice
from .store import load_settings, save_settings, save_user
from .urls import check_url
from .views.welcome import WelcomeDialog
from .report import build_report
from .views.notice import copy_report
from collections import deque
import platform
import PySide6
from . import __version__
from .views.voice_view import VoiceView
from .views.audit_view import AuditView
from .i18n import apply_language, apply_text_size, tr
from .views.credit_view import CreditScreen
from .views.notifications_view import NotificationsScreen
from .views.policy_view import PolicyView
from .voice import build_voice_backend
from .tasks import SessionRunner, ThreadRunner
from .views.approvals_view import ApprovalsView
from .fatigue import FatigueCounter, fatigue_lines
from .hotkey import build_global_hotkey
from .views.chat import ChatView
from .views.memory_view import MemoryView
from .views.models_view import ModelsView
from .views.notice import NoticeBar
from .views.plan_view import PlanView
from .views.settings_view import SettingsView
from .views.sign_in import SignInView

NAV = ("Chat", "Plan", "Memory", "Approvals", "Tasks", "Models", "Settings", "Voice", "Audit", "Policy", "Credit",
       "Notifications")
HEAT_TEXT = {"normal": "Heat: normal", "warm": "Heat: warm", "hot": "Heat: hot, smaller work",
             "critical": "Heat: critical, background work paused"}
SAFE_MODE_TEXT = "Safe mode is ON, read only. Only read tools run, and background tasks wait."
STOP_LABEL = "Stop all my tasks"  # POST /tasks/stop: this user's tasks only; the global switch is admin-only
POLL_MS = 5000


def build_api(settings: Settings, mock: bool) -> MahikiApi:
    if mock:
        return MockApi()
    return HttpApi(settings.server_url, settings.user_name)


def build_probe(settings: Settings, mock: bool) -> Probe:
    if mock:  # mock mode shows everything ready; tests and screenshots set their own
        return FakeProbe(server=True, ollama_running=True, installed=set(models_from(settings)))
    return HttpProbe(settings.server_url, settings.ollama_url)


def models_from(settings: Settings) -> dict[str, str]:
    return {"chat": settings.chat_model, "code": settings.code_model, "small": settings.small_model}


class _HotkeyBridge(QObject):
    """A system-wide key press arrives on another thread. This signal hands it to the Qt thread."""

    fired = Signal()


class MainWindow(QMainWindow):
    def __init__(self, qs: QSettings, runner=None, mock: bool = False) -> None:
        super().__init__()
        self.setWindowTitle("Mahiki")
        self.resize(1100, 720)
        self.setMinimumSize(800, 600)  # the smallest window the screens are checked at (tests/test_small_screens.py)
        self.qs = qs
        self.mock = mock
        self.runner = SessionRunner(runner or ThreadRunner())
        self.settings = load_settings(qs)
        apply_text_size(QApplication.instance(), self.settings.text_size)  # at once
        apply_language(QApplication.instance(), self.settings.language)  # the screens below are built in this language
        self.api = build_api(self.settings, mock)
        self.device_keys = DeviceKeyStore()  # the OS keyring when available, else memory for this run
        self._pending_device = ""  # the device key typed at sign-in, kept once the sign-in works
        self._entry_stores: dict[str, DeviceKeyStore] = {}  # one per server address
        self._pending_entry = ""
        self._apply_device_key()
        self._mock_api = self.api if mock else None
        self._draft = ""  # a message not yet answered; kept across a session that expired
        self._cid = ""  # the open conversation; "" means the server picks one on the next send

        self.sign_in = SignInView()
        self.chat = ChatView()
        self.plan = PlanView()
        self.memory = MemoryView()
        self.approvals = ApprovalsView()
        self.settings_view = SettingsView()
        self.models_view = ModelsView()
        self.tasks_view = TasksView()
        self.notice = NoticeBar()
        self.kill_on = False
        self.kill_bar = self._make_kill_bar()
        self.probe = build_probe(self.settings, mock)

        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setAccessibleName("Sections")
        for name in NAV:
            self.nav.addItem(QListWidgetItem(tr(name)))  # NAV keeps the English names; only the label is translated
        self.nav.currentRowChanged.connect(self._show_section)

        self.sections = QStackedWidget()
        self.voice_backend = build_voice_backend(self.settings.speech_engine, self.settings.speech_model, mock)
        self.voice_view = VoiceView(self.voice_backend, self.runner.inner)
        self.voice_view.talk.pressed.connect(lambda: self.chat.companion.set_state("listening"))
        self.voice_view.talk.released.connect(lambda: self.chat.companion.set_state("idle"))
        self.audit_view = AuditView()
        self.audit_view.refresh.clicked.connect(self.refresh_audit)
        self.policy_view = PolicyView()
        self.policy_view.refresh.clicked.connect(self.refresh_policy)
        self.credit_screen = CreditScreen()
        self.credit_screen.refresh.clicked.connect(self.refresh_credit)
        self.notifications_screen = NotificationsScreen()
        self.notifications_screen.refresh.clicked.connect(self.refresh_notifications)
        for widget in (self.chat, self.plan, self.memory, self.approvals, self.tasks_view, self.models_view,
                       self.settings_view, self.voice_view, self.audit_view, self.policy_view, self.credit_screen,
                       self.notifications_screen):
            self.sections.addWidget(widget)
        main = QWidget()
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.nav)
        body.addWidget(self.sections, 1)
        col = QVBoxLayout(main)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self.kill_bar)  # always visible while signed in
        self.safe_bar = plain_label(SAFE_MODE_TEXT)  # shown only while the server's safe mode is on
        self.safe_bar.setObjectName("safeBar")
        self.safe_bar.setProperty("role", "warn")
        self.safe_bar.setAccessibleName("Safe mode is on")
        self.safe_bar.setWordWrap(True)
        self.safe_bar.hide()
        col.addWidget(self.safe_bar)
        col.addWidget(self.notice)
        col.addLayout(body, 1)

        self.root = QStackedWidget()
        self.root.addWidget(self.sign_in)
        self.root.addWidget(main)
        self.setCentralWidget(self.root)
        self._status_lines: deque[str] = deque(maxlen=50)  # the last 50 status lines, for "Report a problem"
        self._server_version: str | None = None  # from GET /status, for "Report a problem"
        self.statusBar().messageChanged.connect(self._status_lines.append)
        self.heat_badge = QLabel("")  # the thermal limiter's level, read from GET /status; hidden when not reported
        self.heat_badge.setAccessibleName("Heat level")
        self.heat_badge.setVisible(False)
        self.statusBar().addPermanentWidget(self.heat_badge)
        notice = self.settings.extra.get("notice", "")
        self.statusBar().showMessage(notice or "Ready")

        self.sign_in.signed_in.connect(self._signed_in)
        self.chat.send.connect(self._send_chat)
        self.memory.forget_requested.connect(self._forget)
        self.approvals.decided.connect(self._decide)
        self.key_prompt = self._ask_user_key  # tests replace this; the real prompt asks the user
        self.settings_view.saved.connect(self._save_settings)
        self.settings_view.test_requested.connect(self._test_connection)
        self.settings_view.report_requested.connect(self._report_problem)
        self.settings_view.sign_out.connect(self._sign_out)
        self.settings_view.rules_saved.connect(self._save_rules)
        self.models_view.refresh_requested.connect(self.check_health)
        self.tasks_view.create_requested.connect(self._create_task)
        self.tasks_view.select_requested.connect(self._select_task)
        self.tasks_view.decide_requested.connect(self._decide_task)
        self.tasks_view.cancel_requested.connect(self._cancel_task)
        self.tasks_view.refresh_requested.connect(self.refresh_tasks)
        self.chat.panel.new_requested.connect(self._new_chat)
        self.chat.panel.open_requested.connect(self._open_chat)
        self.chat.panel.delete_requested.connect(self._delete_chat)

        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self._poll)
        self.watch = ApprovalWatch()
        self.backoff = Backoff(base_ms=POLL_MS)
        self.notify = self._notify  # tests replace this to see what would be shown
        self.tray = self._make_tray()

        self._add_shortcuts()
        self.fatigue = FatigueCounter(qs)
        self.approvals.expired.connect(self._approval_expired)
        self._hotkey_bridge = _HotkeyBridge()
        self._hotkey_bridge.fired.connect(self._stop_if_signed_in)
        self.global_hotkey_backend = build_global_hotkey(True)  # the setting decides whether it runs
        self._apply_global_hotkey()
        # Always start on sign-in: the key is never saved, so a saved name alone cannot log in.
        self.sign_in.prefill(self.settings.user_name)
        self.root.setCurrentIndex(0)

    # --- navigation -------------------------------------------------------
    def _add_shortcuts(self) -> None:
        for i in range(min(len(NAV), 9)):  # Ctrl+1 to Ctrl+9; later screens are reached by clicking
            act = QAction(self)
            act.setShortcut(QKeySequence(f"Ctrl+{i + 1}"))
            act.triggered.connect(lambda _=False, row=i: self.nav.setCurrentRow(row))
            self.addAction(act)
        stop = QAction(self)  # Stop all my tasks, from any screen of this window
        stop.setShortcut(QKeySequence("Ctrl+Shift+K"))
        stop.triggered.connect(self._stop_if_signed_in)
        self.addAction(stop)

    def _stop_if_signed_in(self) -> None:
        if self.root.currentIndex() == 1:  # the main screens; the sign-in screen has no tasks to stop
            self.stop_my_tasks()

    def _apply_global_hotkey(self) -> None:
        """Starts or stops the optional system-wide key, as the Settings toggle says."""
        backend = self.global_hotkey_backend
        backend.stop()
        if not self.settings.global_hotkey:
            note = "Off. Turn it on to stop your tasks from any window. It needs the optional pynput package."
        elif not backend.available():
            note = backend.unavailable_reason()
        else:
            backend.start(self._hotkey_bridge.fired.emit)
            note = backend.unavailable_reason()
        self.settings_view.show_hotkey_note(note)

    def _show_section(self, row: int) -> None:
        if row < 0:
            return
        self.sections.setCurrentIndex(row)
        if NAV[row] == "Memory":
            self.refresh_memory()
        elif NAV[row] == "Approvals":
            self.refresh_approvals()
        elif NAV[row] == "Tasks":
            self.refresh_tasks()
        elif NAV[row] == "Models":
            self.check_health()
        elif NAV[row] == "Audit":
            self.refresh_audit()
        elif NAV[row] == "Policy":
            self.refresh_policy()
        elif NAV[row] == "Credit":
            self.refresh_credit()
        elif NAV[row] == "Notifications":
            self.refresh_notifications()
        elif NAV[row] == "Settings":
            self.settings_view.load(self.settings)
            self.settings_view.show_fatigue(fatigue_lines(self.fatigue.today()))
            self.runner.submit(self.api.get_rules, self.settings_view.show_rules, self._failed("Rules"))

    def _enter_app(self) -> None:
        self.root.setCurrentIndex(1)
        self.nav.setCurrentRow(0)
        self.chat.companion.setVisible(self.settings.show_companion)
        self._maybe_welcome()
        self.settings_view.user.setText(self.settings.user_name)
        self.timer.setInterval(self.backoff.base_ms)
        self.timer.start()
        self.refresh_approvals()
        self.check_health()
        self.refresh_conversations()
        self.refresh_kill()

    # --- sign in and settings --------------------------------------------
    def _apply_device_key(self) -> None:
        if not self.mock:
            self.api.set_device_key(self.device_keys.load())
            self.api.set_entry_passphrase(self._entry_store().load())

    def _entry_store(self) -> DeviceKeyStore:
        """The passphrase is kept per server address, so changing the address never sends it elsewhere."""
        address = self.settings.server_url
        if address not in self._entry_stores:
            self._entry_stores[address] = DeviceKeyStore(account=f"entry-passphrase {address}")
        return self._entry_stores[address]

    def _signed_in(self, name: str, key: str) -> None:
        device = self.sign_in.device.text().strip() or self.device_keys.load()
        if not device and not self.mock:
            self.sign_in.show_error(DEVICE_NOT_PAIRED)  # first run on this computer: the key is pasted once
            return
        entry = self.sign_in.passphrase.text() or ("" if self.mock else self._entry_store().load())
        if not all(" " <= ch <= "~" for ch in entry):
            self.sign_in.show_error("The server passphrase can only hold plain English letters, digits and symbols.")
            return
        self.api.set_device_key(device)
        self.api.set_entry_passphrase(entry)
        self._pending_entry = entry
        self.sign_in.passphrase.clear()
        self._pending_device = device  # kept in the keyring only after the sign-in works
        self.sign_in.device.clear()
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
        if self._pending_device and not self.mock:
            self.device_keys.save(self._pending_device)  # this computer's device key, not the user's key
        self._pending_device = ""
        if self._pending_entry and not self.mock:
            self._entry_store().save(self._pending_entry)
        self._pending_entry = ""
        save_user(self.qs, name)  # the name only; the user's key is never saved
        self.settings.user_name = name
        self.statusBar().showMessage("Signed in", 3000)
        self._enter_app()
        if self._draft:  # the message that was waiting when the session ended goes back in the box
            self.chat.input.setPlainText(self._draft)
            self.nav.setCurrentRow(0)
            self.statusBar().showMessage("Your message is back in the box. Press Send to send it.", 8000)

    def _login_failed(self, message: str) -> None:
        self.sign_in.set_busy(False)
        if message == SERVER_DOWN:
            self.sign_in.show_server_down(SERVER_FIX)
        elif message == LOCKED or is_device_problem(message):
            self.sign_in.show_error(message)
        else:
            self.sign_in.show_error(f"Could not sign in: {message}")
        self.statusBar().showMessage("Sign-in failed", 5000)

    def _maybe_welcome(self) -> None:
        """The welcome opens once. Closing it in any way marks it as seen."""
        if bool(self.qs.value("welcome/seen", False, type=bool)):
            return
        self._welcome = WelcomeDialog(self)
        self._welcome.finished.connect(lambda _code=0: self.qs.setValue("welcome/seen", True))
        self._welcome.open()

    def _test_connection(self) -> None:
        """Checks the addresses in the form, not the saved ones. Nothing is saved."""
        server, ollama, models = self.settings_view.connection_inputs()
        for label, raw in (("Server address", server), ("Ollama address", ollama)):
            check = check_url(raw)
            if not check.ok:
                self.settings_view.show_test_result(f"{label}: {check.message}")
                return
        probe = build_probe(Settings(server_url=server, ollama_url=ollama), self._mock_api is not None)
        self.settings_view.show_test_result("Testing...")
        self.runner.submit(lambda: connection_report(probe, server, ollama, models),
                           self.settings_view.show_test_result, self._failed("Test"))

    def _report_problem(self) -> None:
        """Builds the report and copies it. Keys and tokens the app holds are removed before the text is made."""
        secrets = [self.sign_in.key.text(), getattr(self.api, "_token", ""), getattr(self.api, "_entry", ""),
                   self.sign_in.passphrase.text()]
        text = build_report(app_version=__version__, python_version=platform.python_version(),
                            platform_text=platform.platform(), qt_version=PySide6.__version__,
                            server_url=self.settings.server_url, server_api="v1",
                            status_lines=list(self._status_lines), secrets=[s for s in secrets if s],
                            server_version=self._server_version)
        if copy_report(text):
            self.settings_view.show_report_result("Report copied to the clipboard. Paste it into your message.")
        else:
            self.settings_view.show_report_result("Nothing to copy yet.")

    def _new_session(self) -> None:
        """Another user or server from here on: late replies are dropped and the old data leaves the screen."""
        self.runner.new_session()
        self.chat.set_busy(False)
        self.chat.companion.set_state("idle")
        self.approvals.show_pending([])
        self.tasks_view.clear()
        self.memory.show_facts([])
        self.plan.show_steps([])
        self.voice_view.transcript.clear()
        for view in (self.audit_view, self.policy_view, self.credit_screen, self.notifications_screen):
            view.lines.clear()

    def _sign_out(self, keep_draft: bool = False) -> None:
        old = self.api
        if not self.mock:
            self.runner.submit(old.logout, lambda _: None, lambda _: None)  # ends the server session too
        self._new_session()
        save_user(self.qs, "")
        self.settings.user_name = ""
        self.timer.stop()  # no polling once signed out
        self.watch.reset()
        self.backoff.reset()
        self._set_tray_tooltip(0)
        self.api = build_api(self.settings, self.mock)  # drops the in-memory login token
        self._apply_device_key()
        self._cid = ""
        self.chat.clear_transcript()
        self.chat.panel.show_list([], "")
        self.sign_in.prefill("")
        self.root.setCurrentIndex(0)
        if not keep_draft:
            self._draft = ""  # a person who signs out on purpose takes nothing with them

    def _save_settings(self, new: Settings) -> None:
        new.user_name = self.settings.user_name
        old_server, old_api = self.settings.server_url, self.api
        language_changed = new.language != self.settings.language
        self.settings = new
        save_settings(self.qs, new)
        apply_text_size(QApplication.instance(), new.text_size)
        if language_changed:
            self.statusBar().showMessage(tr("Restart the app to finish changing the language."), 10000)
        self.probe = build_probe(new, self.mock)
        self.chat.companion.setVisible(new.show_companion)
        self._apply_global_hotkey()
        self.voice_backend = build_voice_backend(new.speech_engine, new.speech_model, self.mock)
        self.voice_view.set_backend(self.voice_backend)
        if not self.mock and new.server_url != old_server:
            # A new server address needs a new login. The old session ends on the old server first.
            self.runner.submit_urgent(old_api.logout, lambda _r: None, lambda _m: None)
            self._new_session()
            self.api = build_api(new, False)
            self._apply_device_key()
        self.check_health()
        self.statusBar().showMessage("Settings saved", 4000)

    # --- chat, plan, approvals, memory ----------------------------------
    def _send_chat(self, text: str) -> None:
        self._draft = text
        self.chat.set_busy(True)
        self.chat.companion.set_state("thinking")
        self.statusBar().showMessage("Mahiki is working...")
        cid = self._cid
        self.runner.submit(lambda: self.api.chat(text, cid), self._chat_done, self._failed("Chat"))

    def _chat_done(self, reply) -> None:
        self._draft = ""
        if reply.conversation_id:
            self._cid = reply.conversation_id
        self.chat.set_busy(False)
        self.chat.companion.speak_then_settle()
        detail = " · ".join(reply.checks) if reply.checks else ""
        who = speaker(reply.specialist)
        self.chat.add_message(who, reply.text or "(no text)", detail)
        self.statusBar().showMessage("Ready", 3000)
        if reply.state == "failed" and "model error" in reply.text.lower():
            self.runner.submit(self._gather, self._diagnosed, self._failed("Check"))
        self.refresh_conversations()
        if reply.task_id:
            self.runner.submit(lambda: self.api.plan(reply.task_id),
                               lambda steps: self.plan.show_steps(steps, reply.task_id),
                               self._failed("Plan"))
        self.refresh_approvals()

    def _approval_expired(self, approval_id: int) -> None:
        """The card ran out of time. The server denies it too, so nothing ran."""
        self.fatigue.outcome(approval_id, "expired")
        self.statusBar().showMessage("An approval ran out of time and was denied. Nothing ran.", 8000)

    def refresh_approvals(self) -> None:
        self.runner.submit(self.api.pending, self._approvals_loaded, self._approvals_failed)

    def _approvals_loaded(self, items) -> None:
        self.timer.setInterval(self.backoff.succeeded())
        for approval in items:
            self.fatigue.saw(approval.id)
        self.approvals.show_pending(items)
        self.nav.item(NAV.index("Approvals")).setText(f"Approvals ({len(items)})" if items else "Approvals")
        self._set_tray_tooltip(len(items))
        new = self.watch.new_items(items)
        if new and not self.isActiveWindow():
            self.notify(*alert_text(new))

    def _approvals_failed(self, message: str) -> None:
        # Quiet retry: the timer slows down (up to once a minute) while the server is unreachable.
        self.timer.setInterval(self.backoff.failed())
        if message == SESSION_ENDED:
            self._failed("Approvals")(message)
            return
        if is_device_problem(message):
            self.notice.show_notice(Notice(message))  # shown plainly: the owner must pair this computer or free a device
            return
        self.statusBar().showMessage("Approvals: the server is not answering. Checking again soon.", 8000)

    def _make_tray(self):
        """A tray icon where the OS has one. Without one, the app works the same, with alerts in the window."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        tray = QSystemTrayIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning), self)
        menu = QMenu()
        show = menu.addAction("Show Mahiki")
        show.triggered.connect(self._show_window)
        self.tray_kill = menu.addAction(STOP_LABEL)
        self.tray_kill.triggered.connect(self.stop_my_tasks)
        quit_action = menu.addAction("Quit")
        quit_action.triggered.connect(QApplication.quit)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self._show_window() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        tray.setToolTip("Mahiki")
        tray.show()
        return tray

    # --- kill switch and background tasks ------------------------------------
    def _make_kill_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("killBar")
        self.kill_button = QPushButton(STOP_LABEL)
        self.kill_button.setProperty("role", "danger")
        self.kill_button.setMinimumHeight(64)
        self.kill_button.setMinimumWidth(240)
        self.kill_button.setAccessibleName(STOP_LABEL)
        self.kill_button.clicked.connect(self.stop_my_tasks)
        self.kill_status = plain_label(f"Your tasks run normally. {STOP_LABEL} stops only your own tasks.")
        self.kill_status.setWordWrap(True)
        row = QHBoxLayout(bar)
        row.setContentsMargins(8, 6, 8, 6)
        row.addWidget(self.kill_button)
        row.addWidget(self.kill_status, 1)
        return bar

    def _show_kill(self, state) -> None:
        """Shows the server's global switch read-only. Only the admin key changes it, never this app."""
        self.kill_on = state.engaged
        if state.engaged:
            self.kill_status.setText("The server's global stop is ON: new tasks are refused for everyone. "
                                     "Only the server admin can turn it off. Your own stop button still works.")
        else:
            self.kill_status.setText(f"Your tasks run normally. {STOP_LABEL} stops only your own tasks.")
        self.tasks_view.set_kill_on(state.engaged)

    def refresh_kill(self) -> None:
        self.runner.submit(self.api.kill_switch, self._show_kill, lambda _m: None)

    def stop_my_tasks(self) -> None:
        """Stops only the signed-in user's active tasks. No confirmation: stopping is the safe direction and must be quick.
        It runs on a thread of its own, so it never waits behind polls or slow calls."""
        self.statusBar().showMessage("Stopping your tasks...")
        self.runner.submit_urgent(self.api.stop_my_tasks, self._stopped, self._failed("Stop"))

    def _stopped(self, count: int) -> None:
        self.statusBar().showMessage(f"Stopped {count} of your tasks." if count else "You had no active tasks.", 8000)
        self.refresh_kill()
        self.refresh_tasks()

    def refresh_tasks(self) -> None:
        self.runner.submit(self.api.list_tasks, self._tasks_loaded, self._failed("Tasks"))

    def _tasks_loaded(self, tasks) -> None:
        self.tasks_view.show_tasks(tasks, self.tasks_view.selected_id())

    def _select_task(self, task_id: str) -> None:
        self.runner.submit(lambda: self.api.get_task(task_id), self.tasks_view.show_task, self._failed("Task"))

    def _create_task(self, goal, steps, grants, dry_run) -> None:
        def created(task) -> None:
            self.tasks_view.clear_form()
            self.statusBar().showMessage("Task created" + (" as a dry run" if task.dry_run else ""), 4000)
            self.tasks_view.expect(task.id)  # the new task is the one the pane shows, not the old row
            self.tasks_view.show_task(task)
            self.refresh_tasks()
        self.runner.submit(lambda: self.api.create_task(goal, steps, grants, dry_run),
                           created, self._failed("Create task"))

    def _decide_task(self, task_id: str, approve: bool) -> None:
        shown = self.tasks_view.shown_action()
        key = self._key_for_approval() if approve else ""
        if approve and not key:
            return
        if approve and not shown:
            self.statusBar().showMessage("That task is not waiting for approval. Nothing was approved.", 6000)
            return
        self.runner.submit(lambda k=key: self._decide_task_checked(task_id, approve, shown, k),
                           lambda _ok: (self.refresh_tasks(), self._select_task(task_id)),
                           self._failed("Decision"))

    def _decide_task_checked(self, task_id: str, approve: bool, shown: str, key: str) -> bool:
        if approve:  # the task must still wait for the action that is shown, or nothing is approved
            if self.api.get_task(task_id).pending_approval != shown:
                raise ApiError(APPROVAL_CHANGED)
        return self.api.decide_task(task_id, approve, key, action_hash(shown) if approve else "")

    def _cancel_task(self, task_id: str) -> None:
        self.runner.submit(lambda: self.api.cancel_task(task_id),
                           lambda _ok: (self.refresh_tasks(), self._select_task(task_id)),
                           self._failed("Cancel"))

    def _poll(self) -> None:
        """One tick: approvals, the kill switch, safe mode, and tasks while that screen is open. Polls politely."""
        self.refresh_approvals()
        self.refresh_kill()
        self.runner.submit(self.api.status, self._status_seen, lambda _e: None)
        if NAV[self.nav.currentRow()] == "Tasks":
            self.refresh_tasks()

    def _set_tray_tooltip(self, count: int) -> None:
        if self.tray is not None:
            self.tray.setToolTip(f"Mahiki: {count} approval(s) waiting" if count else "Mahiki")

    def _show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _notify(self, title: str, body: str) -> None:
        """Desktop notification: the tray balloon where there is one, otherwise a flash on the taskbar."""
        if self.tray is not None:
            self.tray.showMessage(title, body, QSystemTrayIcon.MessageIcon.Warning, 10000)
        QApplication.alert(self)

    def _decide(self, approval_id: int, approve: bool) -> None:
        if not approve:
            self.runner.submit(lambda: self.api.decide(approval_id, False),
                               lambda ok: self._decided(ok, False, approval_id), self._failed("Decision"))
            return
        shown = self.approvals.shown_action(approval_id)
        if shown is None:  # the card for this id is gone: nothing approved
            self.statusBar().showMessage("That approval is no longer waiting. Nothing was approved.", 6000)
            self.refresh_approvals()
            return
        key = self._key_for_approval()
        if not key:
            return
        # The key is passed on once and not kept: the lambda takes its own copy, then the name is cleared.
        self.runner.submit(lambda k=key: self._approve_checked(approval_id, shown, k),
                           lambda ok: self._decided(ok, True, approval_id),
                           self._failed("Decision"))
        key = ""

    def _approve_checked(self, approval_id: int, shown: str, key: str) -> bool:
        """Re-reads the server first. If this id now means another action, nothing is approved.
        The server does not yet check the action text itself, so a change in the moment between this read
        and the approve is possible; that check belongs on the server (see docs/review)."""
        now = {a.id: a.action for a in self.api.pending()}
        if now.get(approval_id) != shown:
            raise ApiError(APPROVAL_CHANGED)
        return self.api.decide(approval_id, True, key, action_hash(shown))

    def _ask_user_key(self) -> str:
        """Asks for the user's key before one approval. Empty means the user cancelled."""
        text, ok = QInputDialog.getText(self, "Approve one action",
                                        "Type your Mahiki key to approve this one action. It is used once and "
                                        "is not kept.", QLineEdit.EchoMode.Password)
        return text.strip() if ok else ""

    def _key_for_approval(self) -> str:
        key = self.key_prompt()
        if not key:
            self.statusBar().showMessage("Nothing approved. No key was given.", 5000)
        return key

    def _decided(self, ok: bool, approve: bool, approval_id: int | None = None) -> None:
        if ok:
            self.statusBar().showMessage("Approved" if approve else "Denied", 3000)
            if approval_id is not None:
                self.fatigue.outcome(approval_id, "approved" if approve else "denied")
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

    def refresh_audit(self) -> None:
        self.runner.submit(self.api.audit_summary, self._audit_loaded, self.audit_view.show_error)

    def _audit_loaded(self, summary) -> None:
        if summary.safe_mode is not None:  # an audit reply without the field must not hide the banner
            self._set_safe_mode(summary.safe_mode)
        self.audit_view.show_summary(summary)

    def refresh_notifications(self) -> None:
        self.runner.submit(self.api.notify_contacts, self.notifications_screen.show_contacts,
                           self.notifications_screen.show_error)

    def refresh_credit(self) -> None:
        self.runner.submit(self.api.credit, self.credit_screen.show_credit, self.credit_screen.show_error)

    def refresh_policy(self) -> None:
        self.runner.submit(self.api.policy, self.policy_view.show_policy, self.policy_view.show_error)

    def _status_seen(self, status) -> None:
        """Keeps the safe mode banner and the server version in step with GET /status."""
        self._server_version = status.version
        self._set_safe_mode(status.safe_mode)
        self._set_heat(status.heat)

    def _set_heat(self, level: str) -> None:
        """Read-only: shows the limiter's level. It changes nothing on the server."""
        self.heat_badge.setText(HEAT_TEXT.get(level, ""))
        self.heat_badge.setProperty("role", "warn" if level in ("hot", "critical") else "muted")
        self.heat_badge.style().unpolish(self.heat_badge)
        self.heat_badge.style().polish(self.heat_badge)
        self.heat_badge.setVisible(level in HEAT_TEXT)

    def _set_safe_mode(self, on: bool) -> None:
        self.safe_bar.setVisible(bool(on))

    def _failed(self, what: str):
        def show(message: str) -> None:
            self.chat.set_busy(False)
            self.chat.companion.set_state("idle")
            if message == SESSION_ENDED and self.root.currentIndex() == 1:
                self._sign_out(keep_draft=True)
                self.sign_in.show_error("Your session ended. Sign in to send your message again. It is kept.")
                return
            if message == SERVER_DOWN:
                self.notice.show_notice(server_notice())
                self.statusBar().showMessage("The Mahiki server is not running", 8000)
                return
            if is_device_problem(message):
                self.notice.show_notice(Notice(message))
                self.statusBar().showMessage(f"{what} stopped: {message}", 8000)
                return
            self.statusBar().showMessage(f"{what} failed: {message}", 8000)
        return show

    # --- conversations --------------------------------------------------
    def refresh_conversations(self) -> None:
        self.runner.submit(self.api.list_conversations,
                           lambda items: self.chat.panel.show_list(items, self._cid),
                           self._failed("Chats"))

    def _new_chat(self) -> None:
        def started(cid: str) -> None:
            self._cid = cid
            self.chat.clear_transcript()
            self.chat.panel.new_button.setFocus()
            self.statusBar().showMessage("New chat started", 3000)
            self.refresh_conversations()
        self.runner.submit(self.api.new_conversation, started, self._failed("New chat"))

    def _open_chat(self, cid: str) -> None:
        def opened(lines) -> None:
            self._cid = cid
            self.chat.show_lines(lines)
            self.refresh_conversations()
        self.runner.submit(lambda: self.api.open_conversation(cid), opened, self._failed("Open chat"))

    def _confirm_delete(self) -> bool:
        answer = QMessageBox.question(self, "Delete this chat?",
                                      "This chat and its messages will be removed. This cannot be undone.",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def _delete_chat(self, cid: str) -> None:
        if not self._confirm_delete():
            return

        def deleted(ok) -> None:
            if cid == self._cid:
                self._cid = ""
                self.chat.clear_transcript()
            self.statusBar().showMessage("Chat deleted" if ok else "That chat was already gone", 4000)
            self.refresh_conversations()
        self.runner.submit(lambda: self.api.delete_conversation(cid), deleted, self._failed("Delete chat"))

    # --- first run and error states ------------------------------------
    def _gather(self):
        """Runs off the UI thread. Returns (server_up, OllamaState).

        Real use asks the server's GET /status, which knows the installed models and the routes.
        When the server is down, the app checks Ollama itself as a fallback. Mock mode uses the probe.
        """
        if self.mock:
            return self.probe.server_running(), self.probe.ollama()
        try:
            status = self.api.status()
        except ApiError:
            return False, self.probe.ollama()
        installed = frozenset(m.name for m in status.models if m.installed)
        return status.server_up, OllamaState(bool(status.ollama_reachable), installed)

    def check_health(self) -> None:
        self.runner.submit(self._gather, self._health_loaded, self._failed("Check"))

    def _health_loaded(self, result) -> None:
        server_ok, state = result
        models = models_from(self.settings)
        self.models_view.show_state(server_ok, state.running, model_rows(models, state))
        notice = health_notice(server_ok, state, models)
        if notice is None:
            self.notice.clear()
        else:
            self.notice.show_notice(notice)

    def _diagnosed(self, result) -> None:
        _, state = result
        self.notice.show_notice(chat_failure_notice(state, models_from(self.settings)))
