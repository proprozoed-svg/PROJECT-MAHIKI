"""Family alerts, part 1: the senders (adapters) and the config file. Stdlib only.

- Everything is off by default. No config file, or "enabled": false, means nothing is sent.
- Credentials live in MAHIKI_HOME/notify.json, which must be owner-only (0600) on POSIX.
  Values are never logged, and error messages name a field, never its value.
- Adapters: android_sms (an open-source SMS gateway app on a phone with the family SIM),
  twilio (optional SMS), whatsapp (official WhatsApp Cloud API, template messages only).
- Each adapter has one host. The egress check in notify_store allows only those hosts.
- Errors are split: Transient (offline, timeout, 429, 5xx) is retried later, Permanent is not.
- Tests use FakeNotifier. No test makes a real network call.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

CONFIG_NAME = "notify.json"
HTTP_TIMEOUT_S = 15
MAX_TEXT = 600  # characters per message; longer text is cut
MAX_REPLY_BYTES = 64_000
DEFAULT_PER_USER_PER_HOUR = 6
DEFAULT_TOTAL_PER_HOUR = 30
DEFAULT_CALLS_PER_USER_PER_HOUR = 3
E164 = re.compile(r"\+[1-9]\d{6,14}")


class NotifyError(Exception):
    """Base class. Messages never contain credentials, URLs or message text."""


class Transient(NotifyError):
    """Try again later: offline, timeout, too many requests, or a server error.
    maybe_sent: the request had gone out before it failed, so the message may have been delivered."""

    def __init__(self, message: str = "", maybe_sent: bool = False) -> None:
        super().__init__(message)
        self.maybe_sent = maybe_sent


class Permanent(NotifyError):
    """Do not retry: bad number, rejected credentials, or a refused template."""


class ConfigError(ValueError):
    """The config file is wrong. The message names the field, never the value."""


def valid_phone(value: object) -> bool:
    """E.164 only: a plus sign, a country code, then digits. No spaces."""
    return isinstance(value, str) and E164.fullmatch(value) is not None


def one_line(text: str) -> str:
    """Single line, no runs of spaces, capped. WhatsApp template parameters need this."""
    return " ".join(str(text).split())[:MAX_TEXT]


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib copies the Authorization header to wherever a redirect points, which would hand the
    gateway password or API token to a host outside the allow-list. So no redirect is followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(request: urllib.request.Request):
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect]
    if request.type == "http":  # plain http (the phone on a private network): never hand it to a proxy
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=HTTP_TIMEOUT_S)


def _post(url: str, headers: dict[str, str], data: bytes) -> dict:
    """POST and return the JSON reply. Errors carry no URL, headers or body."""
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with _open(request) as reply:
            raw = reply.read(MAX_REPLY_BYTES)
    except urllib.error.HTTPError as exc:  # must come before URLError: it is a subclass
        if exc.code == 429:
            raise Transient("provider answered 429") from None
        if exc.code >= 500:  # a gateway can send the text and still answer 502 or 504
            raise Transient(f"provider answered {exc.code}", maybe_sent=True) from None
        raise Permanent(f"provider refused the message ({exc.code})") from None
    except urllib.error.URLError:  # urllib uses this for connecting and sending: the request never arrived whole
        raise Transient("gateway or network unreachable") from None
    except (http.client.HTTPException, socket.timeout, OSError):  # it was sent, and no answer came back
        raise Transient("no answer from the gateway", maybe_sent=True) from None
    try:
        parsed = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class Notifier:
    """One sender. send() returns the provider's message id, or raises Transient or Permanent."""

    name = "base"
    channel = "sms"  # "sms" or "whatsapp": which of a user's channels this adapter serves
    host = ""  # the only host this adapter may contact (egress allow-list)

    def send(self, to: str, text: str, lang: str = "en") -> str:
        raise NotImplementedError


class FakeNotifier(Notifier):
    """For tests. Records what would have been sent. `fail` is a list of "transient" or "permanent"
    answers, used once each before sends start to succeed."""

    name = "fake"
    host = "fake.invalid"

    def __init__(self, channel: str = "sms", fail: list[str] | None = None) -> None:
        self.channel = channel
        self.fail = list(fail or [])
        self.sent: list[tuple[str, str]] = []
        self.langs: list[str] = []

    def send(self, to: str, text: str, lang: str = "en") -> str:
        if self.fail:
            if self.fail.pop(0) == "transient":
                raise Transient("fake outage")
            raise Permanent("fake refusal")
        self.sent.append((to, one_line(text)))
        self.langs.append(lang)
        return f"fake-{len(self.sent)}"


class AndroidSmsGateway(Notifier):
    """Open-source SMS gateway app on an Android phone with the family SIM.

    Sends POST {base_url}/message with Basic auth and a JSON body. Check the path and field names
    against the API page of the app version you install (docs/NOTIFY.md).
    """

    name = "android_sms"
    channel = "sms"

    def __init__(self, base_url: str, username: str, password: str, allow_plain_http: bool = False) -> None:
        parts = urllib.parse.urlsplit(str(base_url or ""))
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ConfigError("android_sms.base_url must be an http or https URL")
        if parts.scheme == "http" and allow_plain_http is not True:
            raise ConfigError("android_sms: use https, or set allow_plain_http to true on a network you trust")
        if not username or not password:
            raise ConfigError("android_sms.username and android_sms.password are required")
        self.base = str(base_url).rstrip("/")
        self.host = parts.hostname
        self._auth = _basic(str(username), str(password))

    def send(self, to: str, text: str, lang: str = "en") -> str:
        body = json.dumps({"message": one_line(text), "phoneNumbers": [to]}).encode("utf-8")
        reply = _post(f"{self.base}/message", {"Authorization": self._auth,
                                              "Content-Type": "application/json"}, body)
        return str(reply.get("id") or "")[:64]


class TwilioSms(Notifier):
    """Optional SMS through Twilio. Needs no phone, but costs per message and goes through Twilio."""

    name = "twilio"
    channel = "sms"
    host = "api.twilio.com"

    def __init__(self, account_sid: str, auth_token: str, from_number: str) -> None:
        if not re.fullmatch(r"AC[0-9a-f]{32}", str(account_sid or "")):
            raise ConfigError("twilio.account_sid does not look right")
        if not auth_token:
            raise ConfigError("twilio.auth_token is required")
        if not valid_phone(from_number):
            raise ConfigError("twilio.from must be an E.164 number")
        self.sid = account_sid
        self.from_number = from_number
        self._auth = _basic(account_sid, str(auth_token))

    def send(self, to: str, text: str, lang: str = "en") -> str:
        url = f"https://{self.host}/2010-04-01/Accounts/{self.sid}/Messages.json"
        form = urllib.parse.urlencode({"To": to, "From": self.from_number, "Body": one_line(text)})
        reply = _post(url, {"Authorization": self._auth,
                            "Content-Type": "application/x-www-form-urlencoded"}, form.encode("utf-8"))
        return str(reply.get("sid") or "")[:64]


class WhatsAppCloudApi(Notifier):
    """Official WhatsApp Business Cloud API. Template messages only: free-form text is refused by Meta
    outside the 24-hour customer window, so the bot sends one approved template with one body parameter.
    Unofficial WhatsApp libraries are not used: they risk a ban on the number (docs/NOTIFY.md)."""

    name = "whatsapp"
    channel = "whatsapp"
    host = "graph.facebook.com"

    def __init__(self, phone_number_id: str, access_token: str, template: str,
                 language: str = "en", api_version: str = "v21.0",
                 template_hi: str | None = None, language_hi: str = "hi") -> None:
        if not str(phone_number_id or "").isdigit():
            raise ConfigError("whatsapp.phone_number_id must be the digits Meta shows")
        if not access_token:
            raise ConfigError("whatsapp.access_token is required")
        for name in (template, template_hi):
            if name is not None and not re.fullmatch(r"[a-z0-9_]{1,512}", str(name)):
                raise ConfigError("whatsapp template names: lowercase letters, digits and _ only")
        if not template:
            raise ConfigError("whatsapp.template (English) is required")
        if not re.fullmatch(r"v\d+\.\d+", str(api_version)):
            raise ConfigError("whatsapp.api_version looks wrong (for example v21.0)")
        self.phone_number_id = str(phone_number_id)
        self.template = template
        self.language = language
        self.template_hi = template_hi  # Hindi needs its own approved template; no fallback to English
        self.language_hi = language_hi
        self.version = api_version
        self._auth = "Bearer " + str(access_token)

    def send(self, to: str, text: str, lang: str = "en") -> str:
        url = f"https://{self.host}/{self.version}/{self.phone_number_id}/messages"
        if lang == "hi":
            if not self.template_hi:
                raise Permanent("no Hindi WhatsApp template is set in notify.json")
            name, code = self.template_hi, self.language_hi
        else:
            name, code = self.template, self.language
        payload = {
            "messaging_product": "whatsapp",
            "to": to.lstrip("+"),
            "type": "template",
            "template": {
                "name": name,
                "language": {"code": code},
                "components": [{"type": "body", "parameters": [{"type": "text", "text": one_line(text)}]}],
            },
        }
        reply = _post(url, {"Authorization": self._auth, "Content-Type": "application/json"},
                      json.dumps(payload).encode("utf-8"))
        messages = reply.get("messages") or [{}]
        first = messages[0] if isinstance(messages, list) and messages and isinstance(messages[0], dict) else {}
        return str(first.get("id") or "")[:64]


class AndroidCallGateway(Notifier):
    """Places a voice call from the family phone and reads the text with text-to-speech.

    NOT verified against a real app. The stock SMS gateway apps are not known to place calls, so this needs
    a small companion endpoint on the phone with the contract below. Until one exists, leave it off.
    Contract: POST {base_url}/call with JSON {"phoneNumber": "+91...", "text": "...", "language": "hi"}.
    """

    name = "android_call"
    channel = "call"

    def __init__(self, base_url: str, username: str, password: str, allow_plain_http: bool = False) -> None:
        parts = urllib.parse.urlsplit(str(base_url or ""))
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ConfigError("android_call.base_url must be an http or https URL")
        if parts.scheme == "http" and allow_plain_http is not True:
            raise ConfigError("android_call: use https, or set allow_plain_http to true on a network you trust")
        if not username or not password:
            raise ConfigError("android_call.username and android_call.password are required")
        self.base = str(base_url).rstrip("/")
        self.host = parts.hostname
        self._auth = _basic(str(username), str(password))

    def send(self, to: str, text: str, lang: str = "en") -> str:
        body = json.dumps({"phoneNumber": to, "text": one_line(text), "language": lang}).encode("utf-8")
        reply = _post(f"{self.base}/call", {"Authorization": self._auth, "Content-Type": "application/json"}, body)
        return str(reply.get("id") or "")[:64]


VOICE_LANG = {"en": "en-IN", "hi": "hi-IN"}


class TwilioVoice(Notifier):
    """Optional voice call through Twilio. Twilio reads the text with its own voice (TwiML <Say>)."""

    name = "twilio_voice"
    channel = "call"
    host = "api.twilio.com"

    def __init__(self, account_sid: str, auth_token: str, from_number: str) -> None:
        if not re.fullmatch(r"AC[0-9a-f]{32}", str(account_sid or "")):
            raise ConfigError("twilio_voice.account_sid does not look right")
        if not auth_token:
            raise ConfigError("twilio_voice.auth_token is required")
        if not valid_phone(from_number):
            raise ConfigError("twilio_voice.from must be an E.164 number")
        self.sid = account_sid
        self.from_number = from_number
        self._auth = _basic(account_sid, str(auth_token))

    def send(self, to: str, text: str, lang: str = "en") -> str:
        twiml = (f'<Response><Say language="{VOICE_LANG.get(lang, "en-IN")}">'
                 f"{xml_escape(one_line(text))}</Say></Response>")
        url = f"https://{self.host}/2010-04-01/Accounts/{self.sid}/Calls.json"
        form = urllib.parse.urlencode({"To": to, "From": self.from_number, "Twiml": twiml})
        reply = _post(url, {"Authorization": self._auth,
                            "Content-Type": "application/x-www-form-urlencoded"}, form.encode("utf-8"))
        return str(reply.get("sid") or "")[:64]


ADAPTERS: dict[str, type[Notifier]] = {
    "android_sms": AndroidSmsGateway,
    "twilio": TwilioSms,
    "whatsapp": WhatsAppCloudApi,
    "android_call": AndroidCallGateway,
    "twilio_voice": TwilioVoice,
}


@dataclass
class NotifyConfig:
    enabled: bool = False
    adapters: dict[str, Notifier] | None = None  # enabled adapters only, by config section name
    per_user_per_hour: int = DEFAULT_PER_USER_PER_HOUR
    total_per_hour: int = DEFAULT_TOTAL_PER_HOUR
    calls_per_user_per_hour: int = DEFAULT_CALLS_PER_USER_PER_HOUR
    owner_contact: str | None = None  # user name told when the kill switch fires with no task affected

    def __post_init__(self) -> None:
        if self.adapters is None:
            self.adapters = {}

    def adapter_for(self, channel: str) -> Notifier | None:
        """WhatsApp goes to the WhatsApp adapter. SMS goes to the Android gateway first, then Twilio."""
        if channel == "whatsapp":
            return self.adapters.get("whatsapp")
        if channel == "call":  # urgent calls: the phone first, then Twilio voice
            for name in ("android_call", "twilio_voice"):
                if name in self.adapters:
                    return self.adapters[name]
            return None
        for name in ("android_sms", "twilio"):
            if name in self.adapters:
                return self.adapters[name]
        return None

    def allowed_hosts(self) -> frozenset[str]:
        return frozenset(adapter.host for adapter in self.adapters.values())


def _limit(limits: dict, key: str, default: int) -> int:
    value = limits.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10_000:
        raise ConfigError(f"limits.{key} must be a whole number from 1 to 10000")
    return value


def load_config(path: str | Path) -> NotifyConfig:
    """Read notify.json. A missing file means off. A file that other accounts can read is refused."""
    path = Path(path)
    if not path.is_file():
        return NotifyConfig(enabled=False)
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise ConfigError(f"{CONFIG_NAME} must be readable by its owner only (chmod 600)")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigError(f"{CONFIG_NAME} is not valid JSON") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{CONFIG_NAME} must hold a JSON object")
    adapters: dict[str, Notifier] = {}
    for name, cls in ADAPTERS.items():
        section = raw.get(name)
        if not isinstance(section, dict) or section.get("enabled") is not True:
            continue
        settings = {k: v for k, v in section.items() if k != "enabled"}
        try:
            adapters[name] = cls(**settings)
        except TypeError:
            raise ConfigError(f"{name}: unknown or missing settings") from None
    limits = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
    return NotifyConfig(
        enabled=raw.get("enabled") is True,
        adapters=adapters,
        per_user_per_hour=_limit(limits, "per_user_per_hour", DEFAULT_PER_USER_PER_HOUR),
        total_per_hour=_limit(limits, "total_per_hour", DEFAULT_TOTAL_PER_HOUR),
        calls_per_user_per_hour=_limit(limits, "calls_per_user_per_hour", DEFAULT_CALLS_PER_USER_PER_HOUR),
        owner_contact=_owner_contact(raw.get("owner_contact")),
    )


def _owner_contact(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 64:
        raise ConfigError("owner_contact must be the name of one user (1 to 64 characters)")
    return value.strip()
