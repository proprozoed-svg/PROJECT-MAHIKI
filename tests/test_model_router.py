"""Model config (`mahiki models`, `models set`), route health (breaker and last error), with fakes."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from mahiki.__main__ import main
from mahiki.model_config import (
    FILE_NAME, ModelConfigError, describe, load_config, save_model, valid_model,
)
from mahiki.models import build_models
from mahiki.resilience import RoutedModel
from mahiki.status import build_status


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Ok:
    name = "ok"

    def complete(self, system, user, max_tokens):
        return "fine"


class Broken:
    name = "broken"

    def complete(self, system, user, max_tokens):
        raise ValueError("secret-looking detail that must not be stored")


class Names(unittest.TestCase):
    def test_ollama_style_names_are_accepted(self):
        for name in ("qwen3.5:9b", "phi4-mini", "qwen2.5-coder:7b", "library/llama3:8b", "tiny"):
            self.assertTrue(valid_model(name), name)

    def test_anything_else_is_refused(self):
        for bad in ("", " ", "a b", "x;rm -rf", "../etc", "x:", ":x", "x" * 70, "name\"quote",
                    "x\n", None, 5, "x:" + "y" * 40):
            self.assertFalse(valid_model(bad), repr(bad))


class Saving(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_then_load_round_trips_and_keeps_other_tasks(self):
        save_model(self.home, "chat", "qwen3.5:9b")
        save_model(self.home, "code", "qwen2.5-coder:7b")
        save_model(self.home, "chat", "llama3:8b")
        self.assertEqual(load_config(self.home), {"chat": "llama3:8b", "code": "qwen2.5-coder:7b"})

    def test_no_temporary_file_is_left_behind(self):
        save_model(self.home, "chat", "qwen3.5:9b")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), [FILE_NAME])

    def test_an_unknown_task_or_invalid_name_is_refused_and_nothing_is_written(self):
        with self.assertRaises(ModelConfigError):
            save_model(self.home, "vision", "qwen3.5:9b")
        with self.assertRaises(ModelConfigError):
            save_model(self.home, "chat", "bad name")
        self.assertFalse((self.home / FILE_NAME).exists())

    def test_a_corrupt_file_is_reported_not_guessed(self):
        (self.home / FILE_NAME).write_text("{not json", encoding="utf-8")
        with self.assertRaises(ModelConfigError):
            load_config(self.home)

    def test_a_hand_edited_invalid_entry_is_refused(self):
        (self.home / FILE_NAME).write_text(json.dumps({"chat": "a;b"}), encoding="utf-8")
        with self.assertRaises(ModelConfigError):
            load_config(self.home)

    def test_an_unknown_task_in_the_file_is_refused(self):
        (self.home / FILE_NAME).write_text(json.dumps({"vision": "x"}), encoding="utf-8")
        with self.assertRaises(ModelConfigError):
            load_config(self.home)


class Precedence(unittest.TestCase):
    def test_environment_beats_saved_beats_default(self):
        saved = {"chat": "saved:1"}
        rows = {r["task"]: r for r in describe({"MAHIKI_CODE_MODEL": "env:1"}, saved)}
        self.assertEqual(rows["chat"]["model"], "saved:1")
        self.assertIn("saved", rows["chat"]["source"])
        self.assertEqual(rows["code"]["model"], "env:1")
        self.assertIn("environment", rows["code"]["source"])
        self.assertEqual(rows["small-fast"]["source"], "default")

    def test_the_saved_model_reaches_the_routes(self):
        models = build_models({}, config={"chat": "saved-chat:1", "small-fast": "saved-small:1"})
        study = [r[1].model for r in models["study"].routes]
        self.assertEqual(study, ["saved-chat:1", "saved-small:1"])

    def test_an_environment_value_still_wins_over_the_saved_one(self):
        models = build_models({"MAHIKI_CHAT_MODEL": "env-chat:1"}, config={"chat": "saved-chat:1"})
        self.assertEqual(models["study"].routes[0][1].model, "env-chat:1")


class RouteHealth(unittest.TestCase):
    def test_a_failure_records_the_kind_not_the_message(self):
        clock = FakeClock()
        m = RoutedModel([("local", Broken()), ("cloud", Ok())], clock=clock, health_ttl_s=0)
        m.complete("s", "u", 10)
        info = {r["route"]: r for r in m.route_info()}
        self.assertEqual(info["local"]["last_error"], "ValueError")
        self.assertNotIn("secret", str(m.last_error))
        self.assertEqual(info["local"]["failures"], 1)

    def test_a_success_clears_the_last_error(self):
        clock = FakeClock()
        flaky = {"fail": True}

        class Flaky:
            def complete(self, system, user, max_tokens):
                if flaky["fail"]:
                    raise OSError("down")
                return "ok"

        m = RoutedModel([("local", Flaky())], clock=clock, health_ttl_s=0)
        with self.assertRaises(Exception):
            m.complete("s", "u", 10)
        self.assertEqual(m.route_info()[0]["last_error"], "OSError")
        flaky["fail"] = False
        clock.now += 60
        m.complete("s", "u", 10)
        self.assertIsNone(m.route_info()[0]["last_error"])

    def test_the_breaker_opens_after_repeated_failures(self):
        clock = FakeClock()
        m = RoutedModel([("local", Broken())], failure_threshold=2, clock=clock, health_ttl_s=0)
        for _ in range(2):
            with self.assertRaises(Exception):
                m.complete("s", "u", 10)
        self.assertEqual(m.route_info()[0]["circuit"], "open")

    def test_status_reports_the_last_error_per_route(self):
        models = {"study": RoutedModel([("local-main", Broken())], clock=FakeClock(), health_ttl_s=0)}
        with self.assertRaises(Exception):
            models["study"].complete("s", "u", 10)
        status = build_status(models, probe=lambda url: [])
        self.assertEqual(status["routes"][0]["last_error"], "ValueError")


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv, env=None):
        out = io.StringIO()
        base = {"MAHIKI_HOME": self.home, "MAHIKI_CHAT_MODEL": "", "MAHIKI_CODE_MODEL": "",
                "MAHIKI_SMALL_MODEL": ""}
        base.update(env or {})
        with mock.patch.dict(os.environ, base), redirect_stdout(out):
            code = main(argv)
        return code, out.getvalue()

    def test_models_lists_each_task_with_its_source_and_the_routes(self):
        code, text = self.run_cli(["models"])
        self.assertEqual(code, 0)
        for task in ("chat", "code", "small-fast"):
            self.assertIn(task, text)
        self.assertIn("local-main", text)
        self.assertIn("closed", text)
        self.assertIn("last error: none", text)

    def test_models_set_saves_and_says_when_it_takes_effect(self):
        code, text = self.run_cli(["models", "set", "chat", "qwen3.5:4b"])
        self.assertEqual(code, 0)
        self.assertIn("next starts", text)
        self.assertEqual(load_config(Path(self.home))["chat"], "qwen3.5:4b")
        _, listing = self.run_cli(["models"])
        self.assertIn("saved", listing)

    def test_models_set_warns_when_an_environment_value_overrides_it(self):
        code, text = self.run_cli(["models", "set", "chat", "qwen3.5:4b"], {"MAHIKI_CHAT_MODEL": "env:1"})
        self.assertEqual(code, 0)
        self.assertIn("still wins", text)

    def test_models_set_refuses_a_bad_name_without_saving(self):
        code, text = self.run_cli(["models", "set", "chat", "bad;name"])
        self.assertEqual(code, 1)
        self.assertIn("Not saved", text)
        self.assertFalse((Path(self.home) / FILE_NAME).exists())

    def test_models_set_refuses_an_unknown_task_type_at_the_parser(self):
        with self.assertRaises(SystemExit):
            self.run_cli(["models", "set", "vision", "x"])

    def test_a_corrupt_models_file_stops_the_command_with_a_message(self):
        (Path(self.home) / FILE_NAME).write_text("{bad", encoding="utf-8")
        code, text = self.run_cli(["models"])
        self.assertEqual(code, 2)
        self.assertIn("Refusing to start", text)


if __name__ == "__main__":
    unittest.main()
