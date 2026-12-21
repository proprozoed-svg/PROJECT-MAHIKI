"""Writes one PNG per screen to screenshots/ (offscreen). Run: python3 tools/screenshots.py [outdir]"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.health import FakeProbe  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402


from mahiki_desktop.api import KillSwitch


def main(out):
    os.makedirs(out, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    tmp = tempfile.mkdtemp()
    win = MainWindow(make_qsettings(os.path.join(tmp, "s.ini")), runner=SyncRunner(), mock=True)
    win.resize(1100, 720)
    win.show()
    app.processEvents()
    shots = [("01-sign-in.png", None)]
    win.grab().save(os.path.join(out, "01-sign-in.png"))
    from mahiki_desktop.views.welcome import WelcomeDialog  # first-run welcome, shown once after sign-in
    WelcomeDialog(win).grab().save(os.path.join(out, "00-welcome.png"))
    win.sign_in.name.setText("Asha")
    win.sign_in.key.setText("demo-key")  # the mock accepts any key
    win.sign_in._submit()
    win.chat.input.setPlainText("remember I prefer short answers")
    win.chat._submit()
    win.chat.input.setPlainText("please write the todo file")
    win.chat._submit()
    win.chat.input.setPlainText("explain Newton's second law")
    win.chat._submit()
    # Missing model: the banner shows the exact pull command on every screen.
    win.probe = FakeProbe(server=True, ollama_running=True, installed={"qwen3.5:9b", "phi4-mini"})
    win.check_health()
    for i, name in enumerate(NAV):
        win.nav.setCurrentRow(i)
        app.processEvents()
        win.grab().save(os.path.join(out, f"{i + 2:02d}-{name.lower()}.png"))
    # Tasks: a dry-run task (DRY RUN label) and the stop button after it is pressed.
    win.api.create_task("tidy the notes folder", [{"tool": "fs.read", "args": {"path": "notes.txt"}}],
                        ["fs.read"], True)
    win.nav.setCurrentRow(NAV.index("Tasks"))
    app.processEvents()
    win.grab().save(os.path.join(out, "11-tasks-dry-run.png"))
    win.stop_my_tasks()
    app.processEvents()
    win.grab().save(os.path.join(out, "12-stop-all-my-tasks-done.png"))
    win.api._kill = KillSwitch(True, "now", "admin")  # the server's global stop, read-only here
    win.refresh_kill()
    app.processEvents()
    win.grab().save(os.path.join(out, "13-global-stop-on-read-only.png"))
    win.api._kill = KillSwitch(False, "", "")
    win.nav.setCurrentRow(0)
    # Ollama not running: the chat banner names the fix.
    win.probe = FakeProbe(server=True, ollama_running=False)
    win.check_health()
    win.nav.setCurrentRow(0)
    app.processEvents()
    win.grab().save(os.path.join(out, "08-chat-ollama-down.png"))
    # Mahiki server not running, on the sign-in screen.
    win.probe = FakeProbe(server=False)
    win.sign_in.show_server_down("python -m mahiki serve")
    win.root.setCurrentIndex(0)
    app.processEvents()
    win.grab().save(os.path.join(out, "09-sign-in-server-down.png"))
    # Smallest window the app allows, with the system text 1.5x bigger, to check layout and clipping.
    big = QFont(app.font())
    big.setPointSizeF(app.font().pointSizeF() * 1.5)
    app.setFont(big)
    small = MainWindow(make_qsettings(os.path.join(tmp, "big.ini")), runner=SyncRunner(), mock=True)
    small.resize(760, 520)
    small.show()
    small._enter_app()
    for i, name in enumerate(NAV):
        small.nav.setCurrentRow(i)
        app.processEvents()
        small.grab().save(os.path.join(out, f"10-narrow-large-font-{name.lower()}.png"))
    print("wrote", sorted(os.listdir(out)))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "screenshots"))
