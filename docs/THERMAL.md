# Thermal limiter

The server reads its own temperature, and when the machine runs hot it slows its background work and
its model calls down so it can cool. When it has cooled, it returns to full speed. Chat stays usable
at every level, possibly slower.

Status: built and tested with fake sensors. Not verified on real hardware (see the last section).

## Levels

| Level | Default trigger | Background pace | Model slots | Small tasks | Background pickup |
|---|---|---|---|---|---|
| normal | below 75 C | none | 4 | main model | on |
| warm | 75 C | 1 s after each step | 2 | small model | on |
| hot | 85 C | 3 s after each step | 1 | small model | on |
| critical | 92 C | none | 1 | small model | paused |

- **Pace**: extra wait after each background step, before the next task is picked up. A step that is
  running is never cut short.
- **Model slots**: model calls allowed at once. A call that finds no free slot waits up to 5 minutes,
  then fails with a "busy" message.
- **Small model**: at warm and above, a prompt up to `small_task_chars` (default 2000 characters)
  tries the small local model first. If it fails, the main model is tried as before.
- **Paused**: only urgent tasks are picked up. A task is urgent when it is created with `"urgent": true`
  (default false). Other tasks stay queued and run again when the level drops. An urgent step still takes
  one model slot while it runs; if none is free within a second, it waits for the next pass.

## Going up and down

- **Up is immediate.** The first reading at or above a threshold moves the level up.
- **Down needs cooling.** The temperature must stay below (that level's threshold minus `hysteresis_c`,
  default 5 C) for `cool_s` seconds (default 60). Then the level drops to what the temperature allows.
  The wait then starts again, so going from critical to normal takes at least two cool periods when the
  temperature stops at warm on the way.
- **No flapping.** A dip that is shorter than `cool_s`, or that stays inside the hysteresis band, never
  changes the level. The test suite runs a 200-reading oscillation around a threshold: no level change.

## Sources

Each source is optional, read-only and has a timeout (`sensor_timeout_s`, default 3 s). Nothing needs root.

| Source | Where | Gives | Notes |
|---|---|---|---|
| linux-sysfs | `/sys/class/thermal`, `/sys/class/hwmon` | degrees C | Takes the hottest value. Includes disks and other hwmon chips, so a warm disk can raise the level. |
| macos-pmset | `pmset -g therm` | pressure level 0 to 3 | No degrees. Speed limit 100 is nominal; lower values map to warm, hot, critical. |
| windows-wmi | PowerShell, `MSAcpi_ThermalZoneTemperature` | degrees C | Often empty on real machines. Then the limiter uses load. |
| nvidia-smi | `nvidia-smi`, if installed | degrees C (GPU) | Combined with the other degrees readings: the hottest wins. `[N/A]` is skipped. |
| cpu-load | Linux and macOS: 1-minute load average per core. Windows: WMI `Win32_Processor` | load per core | **A proxy, not heat.** It lags, and it can raise the level to hot at most. It never reaches critical. |

Priority: degrees C from any source, then the macOS pressure level, then CPU load. When no source gives a
value, the level does not change and `GET /status` says so.

A sensor that fails, or does not answer within its timeout, is reported as an error reading. A sensor that
hangs is not asked again until its earlier read has ended. The other sensors keep working.

## Settings: thermal.json

Put `thermal.json` in `MAHIKI_HOME` (default `~/.mahiki`). A missing file means the defaults. Unknown keys,
wrong types and out-of-order thresholds stop the server from starting, with a message that names the problem.

```json
{
  "enabled": true,
  "warm_c": 75,
  "hot_c": 85,
  "critical_c": 92,
  "hysteresis_c": 5,
  "cool_s": 60,
  "load_warm": 0.85,
  "load_hot": 0.95,
  "load_hysteresis": 0.05,
  "small_model": true,
  "small_task_chars": 2000,
  "poll_s": 5,
  "sensor_timeout_s": 3
}
```

Rules checked at start: `warm_c < hot_c < critical_c`, all between 30 and 120 C; `0 < hysteresis_c < warm_c`;
`cool_s` 1 to 3600; `0 < load_warm < load_hot <= 1`; `poll_s` 1 to 300; `sensor_timeout_s` 0.1 to 30.

`"enabled": false` turns the limiter off: the level stays normal and nothing is read.

## What the server shows

- `GET /api/v1/status` has a `thermal` block: `level`, `since_s`, `metric` (`celsius`, `pressure` or `load`),
  `temp_c`, `proxy` (true when the value is load), `source`, `note`, per-source `readings` and the current `policy`.
  No user data and no raw machine names are included.
- Every level change is written to the server journal (`auth.jsonl`) as `thermal_level`, with the old and new
  level and the source name. The temperature value is not written.
- `python3 -m mahiki thermal status` reads the sensors once and prints the level, the source and the limits.
  It does not start the server and writes nothing.

## Code

| File | Role |
|---|---|
| `mahiki/thermal_sensors.py` | the sources, their parsers, and `SensorHub` (timeouts, errors) |
| `mahiki/thermal.py` | config, levels with hysteresis, the controller, the model gate, status text |
| `mahiki/resilience.py` | `RoutedModel` takes a gate and a route hint (small model first) |
| `mahiki/background.py` | worker takes a pace and a pause check |
| `tests/test_thermal.py` | fake sensors, fake clock: curves, flapping, missing sensor, timeouts, config, journal, pause |

## Not verified on real machines

Everything above was tested with sample text, temp folders and fake sensors. Not checked yet:

- Linux: which hwmon chips a real server reports, and whether the hottest one is the CPU.
- macOS: the exact `pmset -g therm` output under throttling, and whether it needs no root on current macOS.
  The mapping from speed limit to pressure level is a guess until a throttled Mac is measured.
- Windows: whether `MSAcpi_ThermalZoneTemperature` answers without admin on the server PC. Most machines give
  nothing there, so expect the load proxy.
- NVIDIA: the driver's real output with a GPU under load.
- Real heat: how fast each level cools the server, and whether the default thresholds suit the server PC.
  The numbers are starting points.
- Pause at critical with a real queued task on a real run (the test checks the pause flag and the worker's
  pickup, not a live task).

## Owner alert at critical

Each time the level reaches critical, the server writes a `thermal_alert` line to the journal and sets
`at_critical` and `critical_count` in the status block. It calls `Service.alert_hook` if one is set. The family
notifier (PR #18) is not merged into this branch yet, so no hook is attached: the journal and the status flag are the
alert until it is. Wiring it is one line in `Service.__init__`.

Not built: a per-user limit.
