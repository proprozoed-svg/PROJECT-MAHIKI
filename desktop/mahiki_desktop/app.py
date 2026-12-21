"""Entry point. Works the same on Windows, Linux and macOS; no OS-specific code."""
from __future__ import annotations

import argparse
import sys

from PySide6.QtWidgets import QApplication

from . import __version__, theme
from .main_window import MainWindow
from .store import make_qsettings


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="mahiki-desktop")
    p.add_argument("--mock", action="store_true", help="use the scripted in-memory backend (no server needed)")
    p.add_argument("--settings-file", help="store settings in this .ini file instead of the OS default")
    p.add_argument("--version", action="version", version=__version__)
    return p.parse_args(argv[1:])


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    app = QApplication.instance() or QApplication(argv)
    app.setApplicationName("Mahiki Desktop")
    theme.apply(app)
    window = MainWindow(make_qsettings(args.settings_file), mock=args.mock)
    window.show()
    return app.exec()
