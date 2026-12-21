"""Saves the user's name and settings. Uses QSettings, which maps to the right place on Windows, Linux and macOS."""
from __future__ import annotations

from PySide6.QtCore import QSettings

from .api import Settings

ORG = "Mahiki"
APP = "Mahiki Desktop"


def make_qsettings(path: str | None = None) -> QSettings:
    """path=None uses the OS default location. Tests pass a temp .ini path."""
    if path is None:
        return QSettings(ORG, APP)
    return QSettings(path, QSettings.Format.IniFormat)


def load_settings(qs: QSettings) -> Settings:
    d = Settings()
    d.server_url = str(qs.value("server/url", d.server_url))
    d.ollama_url = str(qs.value("ollama/url", d.ollama_url))
    d.chat_model = str(qs.value("models/chat", d.chat_model))
    d.code_model = str(qs.value("models/code", d.code_model))
    d.small_model = str(qs.value("models/small", d.small_model))
    d.user_name = str(qs.value("user/name", ""))
    return d


def save_settings(qs: QSettings, s: Settings) -> None:
    qs.setValue("server/url", s.server_url)
    qs.setValue("ollama/url", s.ollama_url)
    qs.setValue("models/chat", s.chat_model)
    qs.setValue("models/code", s.code_model)
    qs.setValue("models/small", s.small_model)
    qs.setValue("user/name", s.user_name)
    qs.sync()


def save_user(qs: QSettings, name: str) -> None:
    qs.setValue("user/name", name)
    qs.sync()
