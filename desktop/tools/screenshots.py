"""Writes one PNG per screen to screenshots/ (offscreen). Run: python3 tools/screenshots.py [outdir]"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mahiki_desktop import theme  # noqa: E402
from mahiki_desktop.main_window import NAV, MainWindow  # noqa: E402
from mahiki_desktop.store import make_qsettings  # noqa: E402
from mahiki_desktop.tasks import SyncRunner  # noqa: E402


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
    win.sign_in.name.setText("Asha")
    win.sign_in.key.setText("demo-key")  # the mock accepts any key
    win.sign_in._submit()
    win.chat.input.setPlainText("remember I prefer short answers")
    win.chat._submit()
    win.chat.input.setPlainText("please write the todo file")
    win.chat._submit()
    win.chat.input.setPlainText("explain Newton's second law")
    win.chat._submit()
    for i, name in enumerate(NAV):
        win.nav.setCurrentRow(i)
        app.processEvents()
        win.grab().save(os.path.join(out, f"{i + 2:02d}-{name.lower()}.png"))
    print("wrote", sorted(os.listdir(out)))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "screenshots"))
