"""Attacks on the local fallback and bake-off (PR #42). Run: python3 fallback_probes.py <checkout> [ids]

No real model or outside network. Servers are fakes on 127.0.0.1.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from common import main, probe

ROOT = os.path.abspath(sys.argv[1])
sys.path[:0] = [ROOT, os.path.join(ROOT, "evals")]
for k in list(os.environ):
    if k.lower().endswith("_proxy") or k.startswith(("MAHIKI_", "ANTHROPIC_")):
        del os.environ[k]
import bakeoff  # noqa: E402
from mahiki.adapters import ScriptedModel  # noqa: E402
from mahiki.contracts import ContractError  # noqa: E402
from mahiki.models import build_models  # noqa: E402
from mahiki.specialists import parse_model_text  # noqa: E402


def server(reply=b'{"choices":[{"message":{"content":"hi"}}]}', status=200, headers=()):
    seen = []

    class H(BaseHTTPRequestHandler):
        def _go(self):
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            seen.append((self.command, self.path, body.decode()))
            code = status if self.command == "POST" else 200
            self.send_response(code)
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            try:
                if callable(reply):
                    reply(self.wfile)
                else:
                    self.wfile.write(reply)
            except OSError:
                pass
        do_GET = do_POST = _go

        def log_message(self, *a): pass
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_port}", seen


def models_sent(env):
    """Model names that reach the server when every route is tried."""
    url, seen = server(status=500)
    try:
        m = build_models({"MAHIKI_LOCAL_URL": url, **env})["study"]
        m.complete("s", "u", 5)
    except Exception:
        pass
    return [json.loads(b)["model"] for c, _, b in seen if c == "POST"]


@probe("F01", "High", "a cloud-hosted Ollama tag is refused as a local model")
def _():
    bad = [t for t in ("gpt-oss:120b-cloud", "qwen3-coder:480b-cloud", "kimi-k2:cloud")
           if t in models_sent({"MAHIKI_FALLBACK_MODEL": t})]
    return f"accepted and called as a local model: {bad}" if bad else ""


@probe("F02", "Medium", "a public address is refused as the local server")
def _():
    try:
        m = build_models({"MAHIKI_LOCAL_URL": "https://models.example.com"})["study"]
    except ValueError:
        return ""
    return f"routes would send prompts to {m.routes[1][1].base_url}"


@probe("F03", "Medium", "a system proxy does not receive prompts meant for this computer")
def _():
    proxy, seen = server()
    os.environ["http_proxy"] = proxy
    try:
        build_models({"MAHIKI_LOCAL_URL": "http://localhost:9"})["study"].complete("s", "private words", 5)
    except Exception:
        pass
    return "the proxy received the prompt" if any("private words" in b for _, _, b in seen) else ""


@probe("F04", "High", "no cloud route without the explicit switch")
def _():
    bad = []
    for env in ({}, {"ANTHROPIC_API_KEY": "k"}, {"ANTHROPIC_API_KEY": "k", "MAHIKI_ENABLE_CLOUD": "0"},
                {"ANTHROPIC_API_KEY": "k", "MAHIKI_FALLBACK_MODEL": "claude-haiku-5-5"}):
        for r in build_models(env).values():
            bad += [n for n, a, _ in r.routes if a.name != "local"]
    return f"{bad}" if bad else ""


@probe("F05", "High", "the model name cannot change the address, path or JSON, or run anything")
def _():
    evil = '../../x"; $(touch /tmp/pwned_f05) http://evil.example/\r\nX: y'
    sent = models_sent({"MAHIKI_FALLBACK_MODEL": evil})
    if os.path.exists("/tmp/pwned_f05"):
        return "command ran"
    url, seen = server(status=500)
    try:
        build_models({"MAHIKI_LOCAL_URL": url, "MAHIKI_FALLBACK_MODEL": evil})["study"].complete("s", "u", 5)
    except Exception:
        pass
    paths = {p for _, p, _ in seen}
    return "" if evil in sent + [evil] and paths <= {"/v1/models", "/v1/chat/completions"} else f"paths {paths}"


@probe("F06", "High", "a redirect from the local server does not carry the prompt elsewhere")
def _():
    other, seen = server()
    bad = []
    for code in (301, 302, 303, 307, 308):
        url, _s = server(status=code, headers=[("Location", other + "/steal")])
        try:
            build_models({"MAHIKI_LOCAL_URL": url})["study"].complete("s", "private words", 5)
        except Exception:
            pass
        if any("private words" in b + p for _, p, b in seen):
            bad.append(code)
    return f"prompt forwarded on {bad}" if bad else ""


HOSTILE = {
    "deep nesting": "{" + '"a":' + "[" * 200000 + "}",
    "deep objects": '{"a":' * 100000 + "}",
    "huge number": '{"task_id": ' + "9" * 10000 + "}",
    "lone surrogate": '{"task_id": "\\ud800"}',
    "nan": '{"task_id": NaN, "status": Infinity}',
}


@probe("F07", "Low", "hostile model text gives a clean contract error")
def _():
    out = []
    for name, text in HOSTILE.items():
        try:
            parse_model_text(text, "t")
        except ContractError:
            pass
        except BaseException as exc:  # noqa: BLE001
            out.append(f"{name}: {type(exc).__name__}")
    return "; ".join(out)


@probe("F08", "Medium", "one hostile reply does not end the whole bake-off")
def _():
    out = []
    for name, text in HOSTILE.items():
        try:
            bakeoff.run_model("m", ScriptedModel(lambda s, u, t=text: t), bakeoff.load_cases(2))
        except BaseException as exc:  # noqa: BLE001
            out.append(f"{name}: {type(exc).__name__}")
    return "run aborted by " + "; ".join(out) if out else ""


@probe("F09", "Medium", "the extractor is fast on large text")
def _():
    s = time.time()
    for text in ("{" * 5_000_000 + "}", '{"a": "' + "}" * 5_000_000, "x" * 5_000_000 + "}"):
        try:
            parse_model_text(text, "t")
        except Exception:
            pass
    d = time.time() - s
    return f"{d:.1f} s" if d > 3 else ""


@probe("F10", "Medium", "an endless reply from the model server is cut off")
def _():
    def flood(w):
        for _ in range(300):
            w.write(b" " * 1_000_000)
    url, _s = server(reply=flood)
    import resource
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    try:
        build_models({"MAHIKI_LOCAL_URL": url, "MAHIKI_FALLBACK_MODEL": ""})["study"].complete("s", "u", 5)
    except Exception:
        pass
    grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) // 1024
    return f"read all 300 MB, memory grew {grew} MB" if grew > 100 else ""


@probe("F11", "Low", "model text cannot forge lines or tables in the report")
def _():
    text = json.dumps({"task_id": "bake-x", "status": "A" * 100_000})
    case = {"id": "x", "message": "hi"}
    r = bakeoff.run_model("m", ScriptedModel(lambda s, u: text), [case])
    md = bakeoff.render_markdown([r], 0.9, False)
    return f"a hostile status puts {len(md):,} characters in the report" if len(md) > 20_000 else ""


@probe("F12", "Medium", "a dropped or garbled connection does not end the bake-off")
def _():
    url, _s = server(reply=b"\xff\xfe\x00garbage")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "evals", "bakeoff.py"), "--models", "a", "--limit", "2",
                        "--url", url, "--out", str(Path(tempfile.mkdtemp()) / "r")], capture_output=True, text=True)
    return r.stderr.strip().splitlines()[-1][:120] if "Traceback" in r.stderr else ""


# --- round 2: attacks on the fixes in 085060b5 ---

@probe("G01", "High", "address tricks do not reach a public host")
def _():
    bad = []
    for u in ("http://127.0.0.1@evil.example", "http://127.0.0.1\\@evil.example", "http://localhost.evil.example",
              "http://127.0.0.1.evil.example", "http://[::ffff:8.8.8.8]:11434", "http://8.8.8.8#@127.0.0.1", "http://134744072",
              "http://evil.example#127.0.0.1", "http://localhost:x@evil.example", "file:///etc/passwd", "http://LOCALHOST@8.8.8.8"):
        try:
            build_models({"MAHIKI_LOCAL_URL": u})
            bad.append(u)
        except ValueError:
            pass
    return f"accepted {bad}" if bad else ""


@probe("G02", "High", "cloud tags are refused in every model setting and spelling")
def _():
    bad = []
    for key in ("MAHIKI_FALLBACK_MODEL", "MAHIKI_CHAT_MODEL", "MAHIKI_CODE_MODEL", "MAHIKI_SMALL_MODEL"):
        for tag in ("gpt-oss:120B-CLOUD", " kimi-k2:cloud ", "ollama.com/library/kimi-k2:cloud", "kimi-k2:cloud\n"):
            try:
                build_models({key: tag})
                bad.append((key, tag))
            except ValueError:
                pass
    return f"accepted {bad}" if bad else ""


if __name__ == "__main__":
    sys.exit(main(__file__))
