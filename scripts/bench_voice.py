#!/usr/bin/env python3
"""Benchmark the Mahiki voice stack on this machine.

Runs whichever tools are installed and skips the rest cleanly:
  STT  : faster-whisper (python) or whisper.cpp binary (whisper-cli)
  LLM  : Ollama HTTP API (tokens/sec from eval_count / eval_duration)
  TTS  : macOS 'say' command, or the kokoro Python package if importable

Prints a plain table and writes a JSON file. No network calls except to a local Ollama.
Usage: python3 scripts/bench_voice.py --wav sample.wav --out bench.json
"""
import argparse, importlib.util, json, os, platform, resource, shutil, subprocess, sys, tempfile, time
import urllib.request

def has_module(name):
    return importlib.util.find_spec(name) is not None

def peak_rss_mb(delta_bytes_kb=None):
    """Peak RSS of child processes so far, in MB. macOS reports bytes, Linux reports KB."""
    rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    if platform.system() == "Darwin":
        return round(rss / (1024 * 1024), 1)
    return round(rss / 1024, 1)

def run_timed(cmd, runner=subprocess.run):
    t0 = time.perf_counter()
    proc = runner(cmd, capture_output=True, text=True)
    return time.perf_counter() - t0, proc.returncode, proc.stdout, proc.stderr

def audio_seconds(wav_path, opener=None):
    import wave
    with (opener or wave.open)(wav_path, "rb") as w:
        return w.getnframes() / float(w.getframerate())

# ---- STT ----
def bench_stt(wav, model="small", has=has_module, which=shutil.which, runner=subprocess.run, rss=peak_rss_mb):
    """Returns a list of result rows (dicts). Skips cleanly when no tool is found."""
    rows = []
    dur = None
    try:
        dur = audio_seconds(wav)
    except Exception as e:
        return [{"stage": "STT", "tool": "-", "status": "skipped", "note": f"bad wav: {e}"}]
    if has("faster_whisper"):
        code = ("import time,sys\nfrom faster_whisper import WhisperModel\n"
                f"m=WhisperModel('{model}',device='cpu',compute_type='int8')\n"
                "t=time.perf_counter()\nsegs,_=m.transcribe(sys.argv[1])\n"
                "n=' '.join(s.text for s in segs)\nprint(time.perf_counter()-t)\n")
        sec, rc, out, err = run_timed([sys.executable, "-c", code, wav], runner)
        if rc == 0:
            t = float(out.strip().splitlines()[-1])
            rows.append({"stage": "STT", "tool": f"faster-whisper {model} int8", "status": "ok",
                         "seconds": round(t, 2), "rtf": round(t / dur, 3), "peak_rss_mb": rss(), "audio_s": round(dur, 2)})
        else:
            rows.append({"stage": "STT", "tool": "faster-whisper", "status": "error", "note": err.strip()[-200:]})
    cli = which("whisper-cli") or os.environ.get("WHISPER_CLI")
    model_path = os.environ.get("WHISPER_MODEL")
    if cli and model_path:
        sec, rc, out, err = run_timed([cli, "-m", model_path, "-f", wav, "-nt"], runner)
        rows.append({"stage": "STT", "tool": "whisper.cpp", "status": "ok" if rc == 0 else "error",
                     "seconds": round(sec, 2), "rtf": round(sec / dur, 3), "peak_rss_mb": rss(), "audio_s": round(dur, 2),
                     **({} if rc == 0 else {"note": err.strip()[-200:]})})
    if not rows:
        rows.append({"stage": "STT", "tool": "-", "status": "skipped",
                     "note": "install faster-whisper, or set WHISPER_CLI and WHISPER_MODEL for whisper.cpp"})
    return rows

# ---- LLM via Ollama ----
def bench_llm(model, host="http://127.0.0.1:11434", prompt="Say hello in five words.", fetch=None):
    fetch = fetch or (lambda url, body: json.loads(urllib.request.urlopen(
        urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}),
        timeout=600).read().decode()))
    try:
        r = fetch(host + "/api/generate", {"model": model, "prompt": prompt, "stream": False})
    except Exception as e:
        return {"stage": "LLM", "tool": f"ollama {model}", "status": "skipped", "note": f"Ollama not reachable: {type(e).__name__}"}
    ec, ed = r.get("eval_count"), r.get("eval_duration")
    if not ec or not ed:
        return {"stage": "LLM", "tool": f"ollama {model}", "status": "error", "note": "no eval_count/eval_duration in reply"}
    return {"stage": "LLM", "tool": f"ollama {model}", "status": "ok", "tokens": ec,
            "tokens_per_s": round(ec / (ed / 1e9), 2), "first_token_s": round(r.get("prompt_eval_duration", 0) / 1e9, 3)}

# ---- TTS ----
def bench_tts(text="Hello, this is a timing test for the voice stack.", has=has_module, which=shutil.which, runner=subprocess.run):
    rows = []
    say = which("say") if platform.system() == "Darwin" else None
    if say:
        out = os.path.join(tempfile.gettempdir(), "bench_say.aiff")
        sec, rc, _, err = run_timed([say, "-o", out, text], runner)
        rows.append({"stage": "TTS", "tool": "macOS say", "status": "ok" if rc == 0 else "error", "seconds": round(sec, 2),
                     **({} if rc == 0 else {"note": err.strip()[-200:]})})
    if has("kokoro"):
        code = ("import time\nfrom kokoro import KPipeline\np=KPipeline(lang_code='a')\n"
                "t=time.perf_counter()\nfor _ in p('" + text + "',voice='af_heart'): pass\nprint(time.perf_counter()-t)\n")
        sec, rc, out, err = run_timed([sys.executable, "-c", code], runner)
        rows.append({"stage": "TTS", "tool": "kokoro", "status": "ok" if rc == 0 else "error",
                     **({"seconds": round(float(out.strip().splitlines()[-1]), 2)} if rc == 0 else {"note": err.strip()[-200:]})})
    if not rows:
        rows.append({"stage": "TTS", "tool": "-", "status": "skipped", "note": "no 'say' command and no kokoro package"})
    return rows

def table(rows):
    cols = ["stage", "tool", "status", "seconds", "rtf", "tokens_per_s", "peak_rss_mb", "note"]
    lines = [" | ".join(c.ljust(14) for c in cols), "-" * (17 * len(cols))]
    for r in rows:
        lines.append(" | ".join(str(r.get(c, "")).ljust(14)[:40] for c in cols))
    return "\n".join(lines)

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", help="16 kHz mono wav sample for STT")
    ap.add_argument("--model", default="small")
    ap.add_argument("--llm", default=os.environ.get("MAHIKI_LLM", ""), help="Ollama model name, e.g. qwen2.5-coder:7b")
    ap.add_argument("--out", default="bench_voice.json")
    a = ap.parse_args(argv)
    rows = []
    if a.wav:
        rows += bench_stt(a.wav, a.model)
    else:
        rows.append({"stage": "STT", "tool": "-", "status": "skipped", "note": "pass --wav"})
    if a.llm:
        rows.append(bench_llm(a.llm))
    else:
        rows.append({"stage": "LLM", "tool": "-", "status": "skipped", "note": "pass --llm or set MAHIKI_LLM"})
    rows += bench_tts()
    print(table(rows))
    with open(a.out, "w") as f:
        json.dump({"machine": platform.platform(), "rows": rows}, f, indent=2)
    print(f"\nwrote {a.out}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
