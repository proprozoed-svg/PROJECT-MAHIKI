"""Thermal limiter, with fake sensors and a fake clock. No real hardware is read here.

Real-machine checks are not done: sysfs, pmset, WMI and nvidia-smi are tested with sample text and
temp folders only. See docs/THERMAL.md.
"""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from mahiki.resilience import RoutedModel
from mahiki.service import Service
from mahiki.thermal import (
    Limiter, ModelGate, ThermalConfig, ThermalConfigError, ThermalController,
    config_from_dict, load_config, policy_for, status_lines,
)
from mahiki.thermal_sensors import (
    CpuLoadSensor, LinuxSysfsSensor, MacPressureSensor, NvidiaSmiSensor, Reading, SensorHub,
    WindowsWmiSensor, parse_nvidia, parse_pmset, parse_wmi_temps,
)


class FakeSensor:
    """Returns the scripted values in order (the last one repeats). None means no source here.
    An exception instance is raised instead of a value."""

    name = "fake"

    def __init__(self, script, name="fake"):
        self.script = list(script)
        self.name = name

    def read(self):
        value = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(value, Exception):
            raise value
        if value is None:
            return None
        return Reading(self.name, celsius=value)


class Clock:
    def __init__(self, start=0.0):
        self.t = start

    def __call__(self):
        return self.t


class SysfsTests(unittest.TestCase):
    def test_reads_zones_and_hwmon_and_skips_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "thermal" / "thermal_zone0").mkdir(parents=True)
            (root / "thermal" / "thermal_zone0" / "temp").write_text("71000\n")
            (root / "hwmon" / "hwmon1").mkdir(parents=True)
            (root / "hwmon" / "hwmon1" / "temp1_input").write_text("86500\n")
            (root / "thermal" / "thermal_zone1").mkdir()
            (root / "thermal" / "thermal_zone1" / "temp").write_text("abc")  # not a number: skipped
            (root / "hwmon" / "hwmon2").mkdir()
            (root / "hwmon" / "hwmon2" / "temp1_input").write_text("200000")  # implausible: skipped
            reading = LinuxSysfsSensor(root / "thermal", root / "hwmon").read()
            self.assertEqual(reading.celsius, 86.5)  # the hottest value wins

    def test_missing_roots_mean_no_sensor(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(LinuxSysfsSensor(Path(tmp) / "a", Path(tmp) / "b").read())


class ParserTests(unittest.TestCase):
    def test_pmset_speed_limit_maps_to_pressure(self):
        self.assertEqual(parse_pmset("CPU_Speed_Limit = 100").pressure, 0)
        self.assertEqual(parse_pmset("CPU_Speed_Limit = 85").pressure, 1)
        self.assertEqual(parse_pmset("CPU_Speed_Limit = 60").pressure, 2)
        self.assertEqual(parse_pmset("CPU_Speed_Limit = 30").pressure, 3)

    def test_pmset_no_warning_is_nominal_and_garbage_is_none(self):
        self.assertEqual(parse_pmset("Note: No thermal warning level has been recorded").pressure, 0)
        self.assertIsNone(parse_pmset("something else entirely"))

    def test_pmset_missing_binary_is_none(self):
        def run(argv, timeout):
            raise FileNotFoundError("pmset")
        self.assertIsNone(MacPressureSensor(run).read())

    def test_wmi_tenths_of_kelvin_convert_to_celsius(self):
        # 3232 tenths of K = 323.2 K = 50.05 C; 2982 = 25.05 C
        reading = parse_wmi_temps("3232\n2982\n")
        self.assertAlmostEqual(reading.celsius, 50.05, places=2)
        self.assertIsNone(parse_wmi_temps(""))

    def test_nvidia_skips_na_and_takes_max(self):
        self.assertEqual(parse_nvidia("[N/A]\n61\n66\n").celsius, 66.0)
        self.assertIsNone(parse_nvidia("[N/A]\n"))

    def test_nvidia_missing_binary_is_none(self):
        def run(argv, timeout):
            raise FileNotFoundError("nvidia-smi")
        self.assertIsNone(NvidiaSmiSensor(run).read())

    def test_cpu_load_is_per_core_and_clipped(self):
        self.assertAlmostEqual(CpuLoadSensor(lambda: (3.0, 0, 0), lambda: 4).read().load, 0.75)
        self.assertEqual(CpuLoadSensor(lambda: (40.0, 0, 0), lambda: 4).read().load, 2.0)
        self.assertIsNone(CpuLoadSensor(None, lambda: 4).read())

    def test_wmi_sensor_nonzero_exit_is_reported_by_hub(self):
        def run(argv, timeout):
            raise RuntimeError("exit 1")
        hub = SensorHub([WindowsWmiSensor(run)], timeout_s=1)
        readings = hub.read_all()
        self.assertEqual(readings[0].error, "RuntimeError")


class HubTests(unittest.TestCase):
    def test_missing_sensor_is_skipped_and_broken_sensor_is_reported(self):
        hub = SensorHub([FakeSensor([None], "gone"), FakeSensor([ValueError("bad")], "broken")], timeout_s=1)
        readings = hub.read_all()
        self.assertEqual([(r.source, r.error) for r in readings], [("broken", "ValueError")])

    def test_hung_sensor_times_out_and_is_not_asked_again_while_stuck(self):
        release = threading.Event()

        class Hung:
            name = "hung"

            def read(self):
                release.wait(5)
                return Reading("hung", celsius=50.0)

        hub = SensorHub([Hung()], timeout_s=0.05)
        try:
            self.assertEqual(hub.read_all()[0].error, "timeout")
            self.assertEqual(hub.read_all()[0].error, "still busy from an earlier read")
        finally:
            release.set()


class LimiterTests(unittest.TestCase):
    def setUp(self):
        self.cfg = ThermalConfig(cool_s=60.0)  # warm 75, hot 85, critical 92, hysteresis 5
        self.clock = Clock()
        self.lim = Limiter(self.cfg, self.clock)

    def feed(self, values, step=10.0):
        changes = []
        for v in values:
            self.clock.t += step
            change = self.lim.observe("celsius", v)
            if change:
                changes.append((self.clock.t, change[1]))
        return changes

    def test_rising_curve_moves_up_at_each_threshold(self):
        changes = self.feed([60, 74, 75, 84, 85, 91, 92, 95])
        self.assertEqual([c[1] for c in changes], ["warm", "hot", "critical"])
        self.assertEqual(self.lim.level, "critical")

    def test_falling_curve_drops_only_after_cool_time_and_in_steps(self):
        self.feed([95])  # critical
        self.assertEqual(self.lim.level, "critical")
        # 80 is below critical minus hysteresis (87), so the timer runs. Level drops to what 80 allows: warm
        start = self.clock.t
        for step in range(1, 8):  # the wait starts at the first reading below; 60 s later is +70 s here
            self.clock.t = start + step * 10
            self.lim.observe("celsius", 80)
        self.assertEqual(self.lim.level, "warm")
        self.assertEqual(self.lim.since, start + 70)
        # 80 is not below warm minus hysteresis (70), so warm holds at 80
        self.clock.t += 500
        self.lim.observe("celsius", 80)
        self.assertEqual(self.lim.level, "warm")
        # 69 is below 70 for 60 s: back to normal
        for step in range(1, 8):
            self.clock.t += 10
            self.lim.observe("celsius", 69)
        self.assertEqual(self.lim.level, "normal")

    def test_short_dip_below_hysteresis_does_not_drop(self):
        self.feed([86])  # hot
        self.clock.t += 10
        self.lim.observe("celsius", 79)  # below 80: timer starts
        self.clock.t += 30
        self.lim.observe("celsius", 82)  # back inside the band: timer resets
        self.clock.t += 10
        self.lim.observe("celsius", 79)  # timer starts again
        self.clock.t += 50
        self.assertIsNone(self.lim.observe("celsius", 79))  # 50 s, not yet 60
        self.assertEqual(self.lim.level, "hot")
        self.clock.t += 10
        self.assertIsNotNone(self.lim.observe("celsius", 79))  # 60 s: drops to warm
        self.assertEqual(self.lim.level, "warm")

    def test_flapping_inside_hysteresis_band_never_changes_level(self):
        self.feed([76])  # warm
        changes = []
        for i in range(200):
            self.clock.t += 1
            value = 74 if i % 2 == 0 else 76  # oscillates around the 75 threshold
            change = self.lim.observe("celsius", value)
            if change:
                changes.append(change)
        self.assertEqual(changes, [])
        self.assertEqual(self.lim.level, "warm")

    def test_load_proxy_never_reaches_critical(self):
        lim = Limiter(self.cfg, self.clock)
        lim.observe("load", 1.0, 0)
        self.assertEqual(lim.level, "hot")


class FakeHub:
    def __init__(self, readings):
        self.readings = readings

    def read_all(self):
        return list(self.readings)


class ControllerTests(unittest.TestCase):
    def controller(self, sensors, cfg=None, clock=None, on_change=None):
        return ThermalController(cfg or ThermalConfig(cool_s=60.0), SensorHub(sensors, timeout_s=1),
                                 clock=clock or Clock(), on_change=on_change)

    def test_rising_and_falling_through_poll(self):
        sensor = FakeSensor([60, 80, 90, 95, 95, 80, 80], name="fake")
        seen = []
        ctl = self.controller([sensor], on_change=lambda o, n, s, v: seen.append((o, n)))
        clock = Clock()
        ctl.clock = clock
        levels = []
        for i in range(7):
            clock.t = i * 30.0
            levels.append(ctl.poll(now=clock.t))
        self.assertEqual(levels[:4], ["normal", "warm", "hot", "critical"])  # 90 C is hot, 95 C is critical
        self.assertEqual(seen[:3], [("normal", "warm"), ("warm", "hot"), ("hot", "critical")])
        self.assertEqual(levels[-1], "critical")  # 80 C is only 30 s into its cool wait; falls are in LimiterTests

    def test_missing_sensor_keeps_level_and_says_so(self):
        ctl = self.controller([FakeSensor([None], name="gone")])
        ctl.limiter.level = "hot"
        self.assertEqual(ctl.poll(now=0), "hot")
        snap = ctl.snapshot()
        self.assertEqual(snap["level"], "hot")
        self.assertIsNone(snap["source"])
        self.assertIn("level unchanged", snap["note"])

    def test_sensor_timeout_keeps_level(self):
        release = threading.Event()

        class Hung:
            name = "hung"

            def read(self):
                release.wait(5)
                return Reading("hung", celsius=99.0)

        ctl = ThermalController(ThermalConfig(), SensorHub([Hung()], timeout_s=0.05), clock=Clock())
        try:
            self.assertEqual(ctl.poll(now=0), "normal")
            self.assertEqual(ctl.snapshot()["readings"][0]["error"], "timeout")
        finally:
            release.set()

    def test_load_proxy_is_marked_as_proxy(self):
        ctl = ThermalController(ThermalConfig(), FakeHub([Reading("cpu-load", load=0.9)]), clock=Clock())
        self.assertEqual(ctl.poll(now=0), "warm")
        snap = ctl.snapshot()
        self.assertTrue(snap["proxy"])
        self.assertEqual(snap["metric"], "load")

    def test_load_proxy_raises_to_warm(self):
        ctl = ThermalController(ThermalConfig(), FakeHub([Reading("cpu-load", load=0.9)]), clock=Clock())
        self.assertEqual(ctl.poll(now=0), "warm")

    def test_macos_pressure_level(self):
        ctl = ThermalController(ThermalConfig(), FakeHub([Reading("macos-pmset", pressure=3)]), clock=Clock())
        self.assertEqual(ctl.poll(now=0), "critical")
        self.assertIsNone(ctl.snapshot()["temp_c"])

    def test_disabled_limiter_never_reads(self):
        class Boom:
            name = "boom"

            def read(self):
                raise AssertionError("must not be read")

        ctl = ThermalController(ThermalConfig(enabled=False), SensorHub([Boom()], timeout_s=1), clock=Clock())
        self.assertEqual(ctl.poll(now=0), "normal")
        ctl.start()  # no thread when off
        self.assertIsNone(ctl._thread)

    def test_status_lines_show_level_and_source(self):
        ctl = self.controller([FakeSensor([80.0], name="linux-sysfs")])
        ctl.poll(now=0)
        text = "\n".join(status_lines(ctl.snapshot()))
        self.assertIn("Level: warm", text)
        self.assertIn("linux-sysfs: 80.0 C", text)


class PolicyTests(unittest.TestCase):
    def test_levels_set_pace_slots_small_model_and_pause(self):
        cfg = ThermalConfig()
        normal = policy_for("normal", cfg)
        self.assertEqual((normal.pace_s, normal.model_slots, normal.small_model, normal.paused), (0.0, 4, False, False))
        warm = policy_for("warm", cfg)
        self.assertEqual((warm.model_slots, warm.small_model, warm.paused), (2, True, False))
        self.assertGreater(policy_for("hot", cfg).pace_s, warm.pace_s)
        self.assertEqual(policy_for("hot", cfg).model_slots, 1)
        self.assertTrue(policy_for("critical", cfg).paused)
        self.assertEqual(policy_for("critical", cfg).model_slots, 1)  # chat stays usable

    def test_route_hint_respects_size_and_switch(self):
        ctl = ThermalController(ThermalConfig(small_task_chars=500), FakeHub([]), clock=Clock())
        self.assertIsNone(ctl.route_hint(100))  # normal: no switch
        ctl.limiter.level = "warm"
        self.assertEqual(ctl.route_hint(100), "local-small")
        self.assertIsNone(ctl.route_hint(501))
        off = ThermalController(ThermalConfig(small_model=False), FakeHub([]), clock=Clock())
        off.limiter.level = "hot"
        self.assertIsNone(off.route_hint(10))


class ConfigTests(unittest.TestCase):
    def test_defaults_are_valid(self):
        ThermalConfig().validate()

    def test_values_from_dict(self):
        cfg = config_from_dict({"warm_c": 70, "hot_c": 80, "critical_c": 90, "cool_s": 30, "small_model": False})
        self.assertEqual((cfg.warm_c, cfg.hot_c, cfg.critical_c, cfg.cool_s, cfg.small_model), (70.0, 80.0, 90.0, 30.0, False))

    def test_bad_values_are_refused(self):
        bad = [
            {"warm_c": 90, "hot_c": 85},  # out of order
            {"hysteresis_c": 0},
            {"nope": 1},  # unknown key
            {"small_model": "yes"},
            {"cool_s": True},
            {"load_warm": 0.99, "load_hot": 0.5},
            {"poll_s": 0},
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ThermalConfigError):
                config_from_dict(data)
        with self.assertRaises(ThermalConfigError):
            config_from_dict([1, 2])

    def test_missing_file_is_defaults_and_bad_json_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "thermal.json"
            self.assertEqual(load_config(path), ThermalConfig())
            path.write_text("{not json")
            with self.assertRaises(ThermalConfigError):
                load_config(path)
            path.write_text(json.dumps({"hot_c": 86}))
            self.assertEqual(load_config(path).hot_c, 86.0)


class GateTests(unittest.TestCase):
    def test_slots_limit_calls_and_release_frees_one(self):
        gate = ModelGate(lambda: 1)
        self.assertTrue(gate.acquire())
        self.assertFalse(gate.acquire(timeout=0.1))
        gate.release()
        self.assertTrue(gate.acquire(timeout=0.1))
        gate.release()
        self.assertEqual(gate.active, 0)


class FakeAdapter:
    def __init__(self, name, log):
        self.name, self.log = name, log

    def complete(self, system, user, max_tokens):
        self.log.append(self.name)
        return "ok"


class FullGate:
    def acquire(self, timeout=0):
        return False

    def release(self):
        raise AssertionError("never acquired")


class RoutedModelTests(unittest.TestCase):
    def test_small_route_goes_first_when_hinted(self):
        log = []
        model = RoutedModel([("local-main", FakeAdapter("main", log)), ("local-small", FakeAdapter("small", log))])
        model.complete("s", "u", 10)
        self.assertEqual(log, ["main"])
        model.route_hint = lambda chars: "local-small"
        model.complete("s", "u", 10)
        self.assertEqual(log, ["main", "small"])

    def test_full_gate_refuses_with_busy_error(self):
        from mahiki.adapters import ModelError
        model = RoutedModel([("local-main", FakeAdapter("main", []))])
        model.gate = FullGate()
        with self.assertRaises(ModelError):
            model.complete("s", "u", 10)


class ServiceIntegrationTests(unittest.TestCase):
    def test_level_change_is_journaled_and_shown_in_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            sensor = FakeSensor([90], name="linux-sysfs")
            svc = Service(tmp, {}, thermal_config=ThermalConfig(), thermal_hub=SensorHub([sensor], timeout_s=1))
            try:
                svc.thermal.clock = clock
                svc.thermal.poll(now=0)
                self.assertEqual(svc.status()["thermal"]["level"], "hot")
                lines = (Path(tmp) / "auth.jsonl").read_text().splitlines()
                events = [json.loads(x) for x in lines]
                changes = [e for e in events if e["event"] == "thermal_level"]
                self.assertEqual(len(changes), 1)
                self.assertEqual(changes[0]["state"], "hot")
                self.assertEqual(changes[0]["reason"], "normal to hot via linux-sysfs")
                line = {k: v for k, v in changes[0].items() if k not in ("ts", "prev")}  # these hold digits by chance
                self.assertNotIn("90", json.dumps(line))  # no temperature value in the journal
            finally:
                svc.close()

    def test_critical_pauses_background_pickup(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {}, thermal_config=ThermalConfig(),
                          thermal_hub=SensorHub([FakeSensor([95], name="linux-sysfs")], timeout_s=1))
            try:
                svc.thermal.poll(now=0)
                self.assertEqual(svc.thermal.policy().level, "critical")
                self.assertTrue(svc.worker.paused())
                self.assertFalse(svc.worker.run_once())
            finally:
                svc.close()

    def test_default_service_has_no_limiter(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {})
            try:
                self.assertEqual(svc.status()["thermal"]["level"], "normal")
                self.assertFalse(svc.status()["thermal"]["enabled"])
            finally:
                svc.close()


class CriticalAlertTests(unittest.TestCase):
    def test_hook_fires_once_on_entering_critical_and_flag_is_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {}, thermal_config=ThermalConfig(),
                          thermal_hub=SensorHub([FakeSensor([95, 95, 95, 60], name="linux-sysfs")], timeout_s=1))
            calls = []
            svc.alert_hook = lambda: calls.append(1)
            try:
                svc.thermal.poll(now=0)
                self.assertEqual(calls, [1])
                svc.thermal.poll(now=10)
                svc.thermal.poll(now=20)
                self.assertEqual(calls, [1])  # staying critical is not a new alert
                thermal = svc.status()["thermal"]
                self.assertTrue(thermal["at_critical"])
                self.assertEqual(thermal["critical_count"], 1)
                events = [json.loads(x) for x in (Path(tmp) / "auth.jsonl").read_text().splitlines()]
                self.assertEqual(len([e for e in events if e["event"] == "thermal_alert"]), 1)
            finally:
                svc.close()

    def test_an_alert_that_is_not_sent_is_still_journaled(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {}, thermal_config=ThermalConfig(),
                          thermal_hub=SensorHub([FakeSensor([95], name="linux-sysfs")], timeout_s=1))
            try:
                svc.thermal.poll(now=0)
                text = (Path(tmp) / "auth.jsonl").read_text()
                self.assertIn("thermal_alert", text)
                self.assertIn("not sent", text)
            finally:
                svc.close()


class UrgentTests(unittest.TestCase):
    def body(self, **extra):
        from mahiki.background import validate_new_task
        return validate_new_task({"goal": "x", "steps": [{"tool": "fs.read", "args": {"path": "a"}}],
                                  "grants": ["fs.read"], "dry_run": True, **extra})

    def owner(self, svc):
        found = svc.users.find("Ann")
        return found.id if found else svc.create_user("Ann")["user"]["id"]

    def test_urgent_flag_is_validated(self):
        from mahiki.background import TaskError, validate_new_task
        self.assertFalse(self.body()["urgent"])
        self.assertTrue(self.body(urgent=True)["urgent"])
        with self.assertRaises(TaskError):
            validate_new_task({"goal": "x", "steps": [{"tool": "fs.read", "args": {}}],
                               "grants": ["fs.read"], "urgent": "yes"})

    def test_at_critical_only_urgent_tasks_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {}, thermal_config=ThermalConfig(),
                          thermal_hub=SensorHub([FakeSensor([95], name="linux-sysfs")], timeout_s=1))
            try:
                normal_id = svc.background.create(self.owner(svc), self.body())
                urgent_id = svc.background.create(self.owner(svc), self.body(urgent=True))
                svc.thermal.poll(now=0)
                self.assertTrue(svc.worker.run_once())  # the urgent task runs (dry run)
                self.assertFalse(svc.worker.run_once())  # the normal one is still waiting
                self.assertGreater(svc.background.get(self.owner(svc), urgent_id)["steps_done"], 0)
                self.assertEqual(svc.background.get(self.owner(svc), normal_id)["state"], "queued")
            finally:
                svc.close()

    def test_the_urgent_flag_cannot_be_set_in_the_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {})
            try:
                task_id = svc.background.create(self.owner(svc), self.body())
                svc.background.db.execute("UPDATE bg_tasks SET urgent = 1")
                svc.worker.run_once()
                self.assertEqual(svc.background.get(self.owner(svc), task_id)["state"], "failed")
            finally:
                svc.close()

    def test_every_user_shares_the_heat_limit(self):
        from mahiki.adapters import ScriptedModel
        from mahiki.resilience import RoutedModel
        model = RoutedModel([("local", ScriptedModel(lambda *_: "ok"))])
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {"default": model}, thermal_config=ThermalConfig(),
                          thermal_hub=SensorHub([FakeSensor([95], name="linux-sysfs")], timeout_s=1))
            try:
                mine = model.fresh()  # each user's own copy, as a workspace makes it
                self.assertIs(mine.gate, svc.gate)
                self.assertEqual(mine.route_hint, svc.thermal.route_hint)
            finally:
                svc.close()

    def test_urgent_step_waits_for_a_model_slot_at_critical(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = Service(tmp, {}, thermal_config=ThermalConfig(),
                          thermal_hub=SensorHub([FakeSensor([95], name="linux-sysfs")], timeout_s=1))
            try:
                urgent_id = svc.background.create(self.owner(svc), self.body(urgent=True))
                svc.thermal.poll(now=0)
                self.assertTrue(svc.gate.acquire())  # the one critical slot is taken by a chat call
                try:
                    self.assertFalse(svc.worker.run_once())  # urgent step does not jump the slot limit
                    self.assertEqual(svc.background.get(self.owner(svc), urgent_id)["steps_done"], 0)
                finally:
                    svc.gate.release()
                self.assertTrue(svc.worker.run_once())
                self.assertGreater(svc.background.get(self.owner(svc), urgent_id)["steps_done"], 0)
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
