# NOT_BUILT (local model fallback and bake-off)

Built and tested here (stdlib only, 145 tests pass):
- LFM2.5 2.6B offline fallback route for chat, behind the existing circuit breaker, swappable with `MAHIKI_FALLBACK_MODEL`.
- Bake-off harness `evals/bakeoff.py` with the 90% schema gate, markdown and JSON report, and a `--stub` mode.

Not built or not run here. These need the user's Mac:
- Real model runs. This thread has no GPU and no Ollama. Nothing here proves that Gemma 4 12B, Qwen3.5 9B or LFM2.5 2.6B produce valid JSON. Tests use deterministic fake models.
- The actual bake-off numbers. Run: `ollama pull gemma4:12b`, `ollama pull qwen3.5:9b`, `ollama pull LiquidAI/lfm2.5-2.6b`, then `python3 evals/bakeoff.py --models gemma4:12b,qwen3.5:9b --out evals/reports/bakeoff`.
- Verifying that the LFM2.5 fallback answers chat well. Run `python3 scripts/check_models.py` and `python3 evals/run_evals.py --show`.
- Memory and speed on a 16 GB or 32 GB Mac while two models are loaded. Ollama loads one model at a time here, but this is not measured.
- Thinking-model output. Qwen3.5 and Gemma 4 may emit reasoning text with braces, which the JSON extractor may mis-read. The bake-off measures this as a real failure, not a bug to hide.
- Tags were checked on the web, not with `ollama pull`: `LiquidAI/lfm2.5-2.6b` (Ollama library) and `gemma4:12b` (ollama.com/library/gemma4). Confirm on the Mac.
- Galaxy J6 (4 GB RAM): no local model runs there. The phone is a client only.

Security settings (PR #42 review):
- Cloud-hosted Ollama tags (`*-cloud`, `*:cloud`) are refused in every model setting and in `--models`. Also set `OLLAMA_NO_CLOUD=1` in Ollama on the Mac.
- `MAHIKI_LOCAL_URL` must be this computer, a private network address, or a Tailscale address. A MagicDNS name needs `MAHIKI_ALLOW_REMOTE_LOCAL=1`.
- Local calls ignore system proxies and refuse redirects. Replies over 2 MB are refused.
