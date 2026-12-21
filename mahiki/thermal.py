"""Thermal limiter: turns sensor readings into one level, and the level into limits.

Levels: normal, warm, hot, critical (defaults: 75, 85, 92 degrees C).
- Going up is immediate: the first reading at or above a threshold moves the level up.
- Going down needs the temperature to stay below (that level's threshold minus hysteresis)
  for cool_s seconds. Then it drops to the level the temperature now allows, and the wait starts
  again for the next step. So a dip that is shorter than cool_s, or stays inside the hysteresis
  band, never changes the level: no flapping.
- Limits per level (see policy_for): background pace, model slots, small model, pause.
- Chat is never paused. At critical it runs with one model slot, so it may be slower.

Metric, in order of preference: degrees C (any sensor), then macOS pressure level, then CPU load
as a proxy (it can reach hot at most). When no source gives a value, the level does not change.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .thermal_sensors import Reading, SensorHub

LEVELS = ("normal", "warm", "hot", "critical")
RANK = {name: i for i, name in enumerate(LEVELS)}
MODEL_WAIT_S = 300.0  # a chat call waits this long for a free model slot, then gives up
SMALL_ROUTE = "local-small"  # the route name build_models gives the small model
CONFIG_NAME = "thermal.json"


class ThermalConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ThermalConfig:
    enabled: bool = True
    warm_c: float = 75.0
    hot_c: float = 85.0
    critical_c: float = 92.0
    hysteresis_c: float = 5.0
    cool_s: float = 60.0
    load_warm: float = 0.85  # CPU load proxy, per core
    load_hot: float = 0.95
    load_hysteresis: float = 0.05
    small_model: bool = True  # at warm and above, small tasks use the small local model
    small_task_chars: int = 2000  # prompt size (system plus user text) that counts as small
    poll_s: float = 5.0
    sensor_timeout_s: float = 3.0

    def validate(self) -> None:
        def need(ok: bool, message: str) -> None:
            if not ok:
                raise ThermalConfigError(message)

        need(30 <= self.warm_c < self.hot_c < self.critical_c <= 120,
             "temperatures must go warm < hot < critical, between 30 and 120 C")
        need(0 < self.hysteresis_c < self.warm_c, "hysteresis_c must be above 0 and below warm_c")
        need(1 <= self.cool_s <= 3600, "cool_s must be 1 to 3600 seconds")
        need(0 < self.load_warm < self.load_hot <= 1.0, "load_warm must be below load_hot, and load_hot at most 1.0")
        need(0 <= self.load_hysteresis < self.load_warm, "load_hysteresis must be at least 0 and below load_warm")
        need(1 <= self.poll_s <= 300, "poll_s must be 1 to 300 seconds")
        need(0.1 <= self.sensor_timeout_s <= 30, "sensor_timeout_s must be 0.1 to 30 seconds")
        need(100 <= self.small_task_chars <= 100_000, "small_task_chars must be 100 to 100000")


def config_from_dict(data: object) -> ThermalConfig:
    if not isinstance(data, dict):
        raise ThermalConfigError("thermal.json must hold a JSON object")
    defaults = ThermalConfig()
    known = asdict(defaults)
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise ThermalConfigError("unknown thermal.json key: " + ", ".join(unknown))
    values: dict[str, Any] = {}
    for key, value in data.items():
        default = known[key]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ThermalConfigError(f"{key} must be true or false")
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ThermalConfigError(f"{key} must be a whole number")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ThermalConfigError(f"{key} must be a number")
            value = float(value)
        values[key] = value
    config = ThermalConfig(**values)
    config.validate()
    return config


def load_config(path: Path) -> ThermalConfig:
    """thermal.json in MAHIKI_HOME. A missing file means the defaults."""
    if not path.exists():
        return ThermalConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ThermalConfigError(f"{CONFIG_NAME} cannot be read ({type(exc).__name__})") from exc
    return config_from_dict(data)


@dataclass(frozen=True)
class Policy:
    level: str
    pace_s: float  # extra wait after each background step before the next pickup
    model_slots: int  # model calls allowed at once
    small_model: bool  # small tasks use the small local model
    paused: bool  # no background pickup at all


_TABLE = {"normal": (0.0, 4), "warm": (1.0, 2), "hot": (3.0, 1), "critical": (0.0, 1)}


def policy_for(level: str, cfg: ThermalConfig) -> Policy:
    pace, slots = _TABLE[level]
    return Policy(
        level=level,
        pace_s=pace,
        model_slots=slots,
        small_model=cfg.small_model and RANK[level] >= RANK["warm"],
        paused=level == "critical",
    )


def _thresholds(metric: str, cfg: ThermalConfig) -> tuple[dict[str, float], float]:
    if metric == "celsius":
        return {"warm": cfg.warm_c, "hot": cfg.hot_c, "critical": cfg.critical_c}, cfg.hysteresis_c
    if metric == "load":
        return {"warm": cfg.load_warm, "hot": cfg.load_hot}, cfg.load_hysteresis
    if metric == "pressure":
        return {"warm": 1, "hot": 2, "critical": 3}, 0.0
    raise ValueError(metric)


def _raw_level(value: float, thresholds: dict[str, float]) -> str:
    level = "normal"
    for name in ("warm", "hot", "critical"):
        if name in thresholds and value >= thresholds[name]:
            level = name
    return level


class Limiter:
    """The level and its timing. Pure: give it a value and a time, it says whether the level changed."""

    def __init__(self, cfg: ThermalConfig, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.clock = clock
        self.level = "normal"
        self.since = clock()
        self._below_since: float | None = None

    def observe(self, metric: str, value: float, now: float | None = None) -> tuple[str, str] | None:
        """Returns (old, new) when the level changed, else None."""
        now = self.clock() if now is None else now
        thresholds, hysteresis = _thresholds(metric, self.cfg)
        raw = _raw_level(value, thresholds)
        old = self.level
        if RANK[raw] > RANK[old]:
            return self._set(raw, now)  # going up is at once
        if RANK[raw] == RANK[old]:
            self._below_since = None
            return None
        # raw is below the current level: only count time while clearly below its entry threshold
        entry = thresholds.get(old, max(thresholds.values()))
        if value < entry - hysteresis:
            if self._below_since is None:
                self._below_since = now
            if now - self._below_since >= self.cfg.cool_s:
                return self._set(raw, now)
        else:
            self._below_since = None
        return None

    def _set(self, new: str, now: float) -> tuple[str, str]:
        old = self.level
        self.level = new
        self.since = now
        self._below_since = None
        return old, new


def choose(readings: list[Reading]) -> tuple[str | None, float | None, str | None]:
    """(metric, value, sources) from this poll's readings, or (None, None, None) when none is usable."""
    temps = [r for r in readings if r.celsius is not None]
    if temps:
        return "celsius", max(r.celsius for r in temps), ",".join(sorted({r.source for r in temps}))  # type: ignore[type-var]
    pressures = [r for r in readings if r.pressure is not None]
    if pressures:
        return "pressure", float(max(r.pressure for r in pressures)), ",".join(sorted({r.source for r in pressures}))  # type: ignore[type-var]
    loads = [r for r in readings if r.load is not None]
    if loads:
        return "load", max(r.load for r in loads), ",".join(sorted({r.source for r in loads}))  # type: ignore[type-var]
    return None, None, None


OnChange = Callable[[str, str, str, float | None], None]


class ThermalController:
    def __init__(self, cfg: ThermalConfig, hub: SensorHub, clock: Callable[[], float] = time.monotonic,
                 on_change: OnChange | None = None, on_critical: Callable[[], None] | None = None) -> None:
        self.cfg = cfg
        self.hub = hub
        self.clock = clock
        self.on_change = on_change
        self.on_critical = on_critical  # called once each time the level reaches critical (the owner alert hook)
        self.critical_count = 0
        self.limiter = Limiter(cfg, clock)
        self._lock = threading.Lock()
        self._readings: list[Reading] = []
        self._metric: str | None = None
        self._value: float | None = None
        self._source: str | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def policy(self) -> Policy:
        with self._lock:
            return policy_for(self.limiter.level, self.cfg)

    def route_hint(self, prompt_chars: int) -> str | None:
        """The route to try first for this prompt, or None to keep the normal order."""
        return SMALL_ROUTE if self.policy().small_model and prompt_chars <= self.cfg.small_task_chars else None

    def poll(self, now: float | None = None) -> str:
        if not self.cfg.enabled:
            return "normal"
        readings = self.hub.read_all()
        metric, value, source = choose(readings)
        with self._lock:
            self._readings = readings
            self._metric, self._value, self._source = metric, value, source
            change = self.limiter.observe(metric, value, now) if metric is not None else None
            level = self.limiter.level
        if change is not None and self.on_change is not None:
            self.on_change(change[0], change[1], source or "none", value)
        if change is not None and change[1] == "critical":
            with self._lock:
                self.critical_count += 1
            if self.on_critical is not None:
                self.on_critical()
        return level

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            level = self.limiter.level
            policy = policy_for(level, self.cfg)
            metric, value = self._metric, self._value
            return {
                "enabled": self.cfg.enabled,
                "level": level,
                "since_s": round(self.clock() - self.limiter.since, 1),
                "metric": metric,
                "value": None if value is None else round(value, 2),
                "temp_c": round(value, 1) if metric == "celsius" and value is not None else None,
                "proxy": metric == "load",
                "at_critical": level == "critical",
                "critical_count": self.critical_count,
                "source": self._source,
                "note": None if metric is not None else "no usable source; level unchanged",
                "readings": [_reading_dict(r) for r in self._readings],
                "policy": {
                    "pace_s": policy.pace_s,
                    "model_slots": policy.model_slots,
                    "small_model": policy.small_model,
                    "paused": policy.paused,
                },
            }

    def start(self) -> None:
        if not self.cfg.enabled or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="mahiki-thermal", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:  # keep the last level; the next poll tries again
                pass
            self._stop.wait(self.cfg.poll_s)


def _reading_dict(r: Reading) -> dict[str, Any]:
    return {
        "source": r.source,
        "celsius": None if r.celsius is None else round(r.celsius, 1),
        "pressure": None if r.pressure is None else LEVELS[r.pressure],
        "load": None if r.load is None else round(r.load, 2),
        "error": r.error,
    }


class ModelGate:
    """Limits model calls at once. The limit comes from the current level, so it can drop while calls run."""

    def __init__(self, slots: Callable[[], int]) -> None:
        self._slots = slots
        self._cond = threading.Condition()
        self._active = 0

    @property
    def active(self) -> int:
        with self._cond:
            return self._active

    def acquire(self, timeout: float = MODEL_WAIT_S) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._active >= max(1, self._slots()):
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(min(left, 0.5))
            self._active += 1
            return True

    def release(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify_all()


def status_lines(snap: dict[str, Any]) -> list[str]:
    if not snap["enabled"]:
        return [f"Thermal limiter is off ({CONFIG_NAME} sets enabled to false)."]
    lines = [f"Level: {snap['level']} (for {snap['since_s']} s)"]
    if snap["note"]:
        lines.append(f"Note: {snap['note']}")
    else:
        where = snap["source"]
        if snap["metric"] == "celsius":
            lines.append(f"Hottest reading: {snap['temp_c']} C from {where}")
        elif snap["metric"] == "pressure":
            lines.append(f"Thermal pressure: {LEVELS[int(snap['value'])]} from {where} (no degrees)")
        else:
            lines.append(f"CPU load: {snap['value']} per core from {where} (proxy, not heat)")
    p = snap["policy"]
    lines.append(f"Limits: pace {p['pace_s']} s, model slots {p['model_slots']}, "
                 f"small model {'on' if p['small_model'] else 'off'}, paused {'yes' if p['paused'] else 'no'}")
    lines.append("Readings:")
    for r in snap["readings"]:
        if r["error"]:
            lines.append(f"  {r['source']}: error ({r['error']})")
        elif r["celsius"] is not None:
            lines.append(f"  {r['source']}: {r['celsius']} C")
        elif r["pressure"] is not None:
            lines.append(f"  {r['source']}: pressure {r['pressure']}")
        else:
            lines.append(f"  {r['source']}: load {r['load']} per core")
    if not snap["readings"]:
        lines.append("  none (no sensor on this machine)")
    return lines
