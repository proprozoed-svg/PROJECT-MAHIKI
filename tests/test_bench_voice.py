import json, os, sys, tempfile, unittest, wave
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import bench_voice as b

def make_wav(path, seconds=2, rate=16000):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(b"\x00\x00" * rate * seconds)

class Proc:
    def __init__(self, rc=0, out="", err=""): self.returncode, self.stdout, self.stderr = rc, out, err

class Bench(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.wav = os.path.join(self.tmp, "s.wav"); make_wav(self.wav, 2)

    def test_audio_seconds(self):
        self.assertAlmostEqual(b.audio_seconds(self.wav), 2.0, places=3)

    def test_stt_skips_when_nothing_installed(self):
        rows = b.bench_stt(self.wav, has=lambda n: False, which=lambda n: None, runner=None, rss=lambda: 0)
        self.assertEqual(rows[0]["status"], "skipped")

    def test_stt_faster_whisper_fake_timing_and_rtf(self):
        calls = []
        def runner(cmd, capture_output, text):
            calls.append(cmd); return Proc(0, "1.0\n")
        rows = b.bench_stt(self.wav, has=lambda n: n == "faster_whisper", which=lambda n: None, runner=runner, rss=lambda: 123.0)
        self.assertEqual(rows[0]["status"], "ok")
        self.assertEqual(rows[0]["seconds"], 1.0)
        self.assertEqual(rows[0]["rtf"], 0.5)  # 1 s processing / 2 s audio
        self.assertEqual(rows[0]["peak_rss_mb"], 123.0)

    def test_stt_error_is_reported_not_raised(self):
        runner = lambda cmd, capture_output, text: Proc(1, "", "boom")
        rows = b.bench_stt(self.wav, has=lambda n: n == "faster_whisper", which=lambda n: None, runner=runner, rss=lambda: 0)
        self.assertEqual(rows[0]["status"], "error")
        self.assertIn("boom", rows[0]["note"])

    def test_whisper_cpp_needs_model_env(self):
        old = os.environ.pop("WHISPER_MODEL", None)
        try:
            rows = b.bench_stt(self.wav, has=lambda n: False, which=lambda n: "/usr/bin/whisper-cli", runner=None, rss=lambda: 0)
            self.assertEqual(rows[0]["status"], "skipped")
        finally:
            if old: os.environ["WHISPER_MODEL"] = old

    def test_llm_tokens_per_second_from_ollama_fields(self):
        fetch = lambda url, body: {"eval_count": 100, "eval_duration": 2_000_000_000, "prompt_eval_duration": 500_000_000}
        r = b.bench_llm("m", fetch=fetch)
        self.assertEqual(r["status"], "ok"); self.assertEqual(r["tokens_per_s"], 50.0); self.assertEqual(r["first_token_s"], 0.5)

    def test_llm_skips_when_ollama_down(self):
        def fetch(url, body): raise ConnectionError("refused")
        r = b.bench_llm("m", fetch=fetch)
        self.assertEqual(r["status"], "skipped")

    def test_llm_bad_reply_is_error(self):
        r = b.bench_llm("m", fetch=lambda u, b_: {"done": True})
        self.assertEqual(r["status"], "error")

    def test_tts_skips_without_say_or_kokoro(self):
        rows = b.bench_tts(has=lambda n: False, which=lambda n: None, runner=None)
        self.assertEqual(rows[0]["status"], "skipped")

    def test_tts_say_timed_with_fake_runner(self):
        runner = lambda cmd, capture_output, text: Proc(0, "", "")
        old = b.platform.system
        b.platform.system = lambda: "Darwin"
        try:
            rows = b.bench_tts(has=lambda n: False, which=lambda n: "/usr/bin/say", runner=runner)
        finally:
            b.platform.system = old
        self.assertEqual(rows[0]["tool"], "macOS say"); self.assertEqual(rows[0]["status"], "ok")

    def test_main_writes_json_and_skips_cleanly(self):
        out = os.path.join(self.tmp, "o.json")
        rc = b.main(["--out", out])
        self.assertEqual(rc, 0)
        with open(out) as fh: data = json.load(fh)
        self.assertTrue(all(r["status"] in ("ok", "skipped", "error") for r in data["rows"]))
        self.assertIn("rows", data)

if __name__ == "__main__":
    unittest.main()
