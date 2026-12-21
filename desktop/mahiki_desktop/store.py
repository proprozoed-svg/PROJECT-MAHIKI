"""Saves the user's name and settings. Uses QSettings, which maps to the right place on Windows, Linux and macOS."""
from __future__ import annotations

from PySide6.QtCore import QSettings

from .api import Settings
from .i18n import valid_language, valid_text_size
from .urls import check_url

ORG = "Mahiki"
SPEECH_ENGINES = ("none", "faster-whisper")
APP = "Mahiki Desktop"


def make_qsettings(path: str | None = None) -> QSettings:
    """path=None uses the OS default location. Tests pass a temp .ini path."""
    if path is None:
        return QSettings(ORG, APP)
    return QSettings(path, QSettings.Format.IniFormat)


def load_settings(qs: QSettings) -> Settings:
    d = Settings()
    d.server_url = _checked_address(qs, "server/url", d.server_url, "server", d)
    d.ollama_url = _checked_address(qs, "ollama/url", d.ollama_url, "Ollama", d)
    d.chat_model = str(qs.value("models/chat", d.chat_model))
    d.code_model = str(qs.value("models/code", d.code_model))
    d.small_model = str(qs.value("models/small", d.small_model))
    d.user_name = str(qs.value("user/name", ""))
    engine = str(qs.value("speech/engine", d.speech_engine))
    d.speech_engine = engine if engine in SPEECH_ENGINES else "none"
    d.speech_model = str(qs.value("speech/model", d.speech_model)).strip() or "base"
    d.show_companion = bool(qs.value("ui/companion", True, type=bool))
    d.global_hotkey = bool(qs.value("ui/global_hotkey", False, type=bool))
    d.language = valid_language(str(qs.value("ui/language", d.language)))
    d.text_size = valid_text_size(str(qs.value("ui/text_size", d.text_size)))
    return d


def _checked_address(qs: QSettings, key: str, default: str, label: str, d: Settings) -> str:
    """A saved address is checked again on load, because the file can be edited by hand."""
    raw = str(qs.value(key, default))
    check = check_url(raw)
    if check.ok:
        return raw
    d.extra["notice"] = f"Saved {label} address was refused ({check.message}). Using the default."
    return default


def save_settings(qs: QSettings, s: Settings) -> None:
    qs.setValue("server/url", s.server_url)
    qs.setValue("ollama/url", s.ollama_url)
    qs.setValue("models/chat", s.chat_model)
    qs.setValue("models/code", s.code_model)
    qs.setValue("models/small", s.small_model)
    qs.setValue("user/name", s.user_name)
    qs.setValue("speech/engine", s.speech_engine)
    qs.setValue("speech/model", s.speech_model)
    qs.setValue("ui/companion", s.show_companion)
    qs.setValue("ui/global_hotkey", s.global_hotkey)
    qs.setValue("ui/language", valid_language(s.language))
    qs.setValue("ui/text_size", valid_text_size(s.text_size))
    qs.sync()


def save_user(qs: QSettings, name: str) -> None:
    qs.setValue("user/name", name)
    qs.sync()
