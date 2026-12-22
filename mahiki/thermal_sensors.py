"""Temperature, thermal pressure and load readings for the thermal limiter.

Read-only. Each source is optional and has a timeout. No source writes a setting, needs root,
or sends data off the machine.

- Linux: /sys/class/thermal and /sys/class/hwmon, millidegrees C.
- macOS: `pmset -g therm`. It reports a pressure level (0 to 3), not degrees. Unverified on real Macs.
- Windows: WMI MSAcpi_ThermalZoneTemperature through PowerShell, tenths of Kelvin. Often empty on
  real machines, and then the limiter falls back to load. Unverified on real Windows machines.
- NVIDIA GPU: `nvidia-smi`, only if it is installed.
- CPU load: a proxy. It is not heat. Linux and macOS use the 1-minute load average per core;
  Windows uses WMI Win32_Processor LoadPercentage.

A sensor returns a Reading, or None when this machine has no such source. A sensor that fails
raises; SensorHub turns that into a Reading with `error` set, so one bad source never stops the rest.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MAX_FILE_BYTES = 64
MAX_OUT_BYTES = 16_000
MIN_C, MAX_C = -40.0, 150.0  # a value outside this range is not a temperature; it is ignored
MAX_LOAD = 2.0  # load per core is clipped here

Runner = Callable[[list[str], float], str]


@dataclass(frozen=True)
class Reading:
    source: str
    celsius: float | None = None  # hottest reported temperature, degrees C
    pressure: int | None = None  # macOS thermal pressure: 0 nominal, 1 warm, 2 hot, 3 critical
    load: float | None = None  # CPU load per core, a proxy
    error: str | None = None  # why this source gave no usable value


def run_command(argv: list[str], timeout: float) -> str:
    """Run a fixed command with no shell and no user input. Non-zero exit raises RuntimeError."""
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"exit {proc.returncode}")
    return proc.stdout[:MAX_OUT_BYTES]


def _celsius(value: float) -> float | None:
    return value if MIN_C <= value <= MAX_C else None


class LinuxSysfsSensor:
    name = "linux-sysfs"

    def __init__(self, thermal_root: Path = Path("/sys/class/thermal"),
                 hwmon_root: Path = Path("/sys/class/hwmon")) -> None:
        self.thermal_root = thermal_root
        self.hwmon_root = hwmon_root

    def _files(self) -> list[Path]:
        found: list[Path] = []
        for root, pattern in ((self.thermal_root, "thermal_zone*/temp"), (self.hwmon_root, "hwmon*/temp*_input")):
            try:
                found.extend(sorted(root.glob(pattern)))
            except OSError:
                continue
        return found

    def read(self) -> Reading | None:
        temps: list[float] = []
        for path in self._files():
            try:
                raw = path.read_text(encoding="ascii", errors="ignore")[:MAX_FILE_BYTES]
                value = _celsius(int(raw.strip()) / 1000.0)
            except (OSError, ValueError):
                continue
            if value is not None:
                temps.append(value)
        return Reading(self.name, celsius=max(temps)) if temps else None


class MacPressureSensor:
    name = "macos-pmset"

    def __init__(self, run: Runner = run_command, timeout: float = 2.0) -> None:
        self.run = run
        self.timeout = timeout

    def read(self) -> Reading | None:
        try:
            text = self.run(["pmset", "-g", "therm"], self.timeout)
        except FileNotFoundError:
            return None
        return parse_pmset(text)


def parse_pmset(text: str) -> Reading | None:
    speed = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", text)
    if speed:
        limit = int(speed.group(1))
        # 100 means no throttling. Lower means the Mac is already slowing itself down.
        level = 0 if limit >= 100 else 1 if limit >= 80 else 2 if limit >= 50 else 3
        return Reading(MacPressureSensor.name, pressure=level)
    if "No thermal warning level has been recorded" in text:
        return Reading(MacPressureSensor.name, pressure=0)
    return None


def _powershell(run: Runner, script: str, timeout: float) -> str:
    return run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout)


WMI_TEMP_SCRIPT = (
    "Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature "
    "| ForEach-Object { $_.CurrentTemperature }"
)
WMI_LOAD_SCRIPT = "(Get-CimInstance -ClassName Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average"


class WindowsWmiSensor:
    name = "windows-wmi"

    def __init__(self, run: Runner = run_command, timeout: float = 5.0) -> None:
        self.run = run
        self.timeout = timeout

    def read(self) -> Reading | None:
        try:
            text = _powershell(self.run, WMI_TEMP_SCRIPT, self.timeout)
        except FileNotFoundError:
            return None
        return parse_wmi_temps(text)


def parse_wmi_temps(text: str) -> Reading | None:
    temps: list[float] = []
    for token in text.split():
        try:
            tenths_kelvin = float(token)
        except ValueError:
            continue
        value = _celsius(tenths_kelvin / 10.0 - 273.15)
        if value is not None:
            temps.append(value)
    return Reading(WindowsWmiSensor.name, celsius=max(temps)) if temps else None


class NvidiaSmiSensor:
    name = "nvidia-smi"

    def __init__(self, run: Runner = run_command, timeout: float = 2.0) -> None:
        self.run = run
        self.timeout = timeout

    def read(self) -> Reading | None:
        try:
            text = self.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                            self.timeout)
        except FileNotFoundError:
            return None
        return parse_nvidia(text)


def parse_nvidia(text: str) -> Reading | None:
    temps: list[float] = []
    for line in text.splitlines():
        try:
            value = _celsius(float(line.strip()))  # "[N/A]" and blanks are skipped
        except ValueError:
            continue
        if value is not None:
            temps.append(value)
    return Reading(NvidiaSmiSensor.name, celsius=max(temps)) if temps else None


def _clip_load(per_core: float) -> float:
    return min(max(per_core, 0.0), MAX_LOAD)


class CpuLoadSensor:
    """Proxy only: the 1-minute load average per core. Lags real heat. Missing on Windows."""

    name = "cpu-load"

    def __init__(self, loadavg: Callable[[], tuple[float, ...]] | None = getattr(os, "getloadavg", None),
                 cpus: Callable[[], int | None] = os.cpu_count) -> None:
        self.loadavg = loadavg
        self.cpus = cpus

    def read(self) -> Reading | None:
        if self.loadavg is None:
            return None
        try:
            one_minute = self.loadavg()[0]
        except OSError:
            return None
        return Reading(self.name, load=_clip_load(one_minute / (self.cpus() or 1)))


class WindowsCpuLoadSensor:
    name = "cpu-load"

    def __init__(self, run: Runner = run_command, timeout: float = 5.0) -> None:
        self.run = run
        self.timeout = timeout

    def read(self) -> Reading | None:
        try:
            text = _powershell(self.run, WMI_LOAD_SCRIPT, self.timeout)
        except FileNotFoundError:
            return None
        try:
            percent = float(text.strip())
        except ValueError:
            return None
        return Reading(self.name, load=_clip_load(percent / 100.0))


def default_sensors(platform: str | None = None) -> list:
    p = platform or sys.platform
    if p.startswith("linux"):
        return [LinuxSysfsSensor(), NvidiaSmiSensor(), CpuLoadSensor()]
    if p == "darwin":
        return [MacPressureSensor(), CpuLoadSensor()]
    if p.startswith("win"):
        return [WindowsWmiSensor(), NvidiaSmiSensor(), WindowsCpuLoadSensor()]
    return [CpuLoadSensor()]


class SensorHub:
    """Reads every sensor, each in its own helper thread with a timeout. A sensor that hangs is
    reported as a timeout, and it is not asked again until its earlier read has ended."""

    def __init__(self, sensors: list, timeout_s: float = 3.0) -> None:
        self.sensors = list(sensors)
        self.timeout_s = timeout_s
        self._busy: dict[str, threading.Thread] = {}

    def read_all(self) -> list[Reading]:
        out: list[Reading] = []
        for sensor in self.sensors:
            name = sensor.name
            stuck = self._busy.get(name)
            if stuck is not None and stuck.is_alive():
                out.append(Reading(name, error="still busy from an earlier read"))
                continue
            box: dict[str, object] = {}

            def target(sensor=sensor, box=box) -> None:
                try:
                    box["reading"] = sensor.read()
                except Exception as exc:  # a broken sensor is reported, never raised into the limiter
                    box["error"] = type(exc).__name__

            thread = threading.Thread(target=target, name=f"mahiki-thermal-{name}", daemon=True)
            thread.start()
            thread.join(self.timeout_s)
            if thread.is_alive():
                self._busy[name] = thread
                out.append(Reading(name, error="timeout"))
                continue
            self._busy.pop(name, None)
            if "error" in box:
                out.append(Reading(name, error=str(box["error"])))
            elif box.get("reading") is not None:
                out.append(box["reading"])  # type: ignore[arg-type]
        return out


