---
name: mahiki-local-models
description: "Use when choosing, pulling or sizing a local LLM for Mahiki, checking Ollama model tags or RAM fit, running the voice benchmark script, or deciding what runs on the Mac server versus the Galaxy J6 client. Covers tags, weight-size rules, licences, and device roles."
---

# Mahiki local models

Mahiki runs its models on a Mac or home server. The Galaxy J6 (4 GB RAM, 32 GB storage) is a client only: it sends requests and shows replies. It cannot run any of the models below.

## Device roles

- **Mac or laptop server:** runs the store, the embedding model and the local LLM through Ollama. llama.cpp is the fallback.
- **Galaxy J6 client:** view and sync only. No model, no index.

## Sizing rule

- Weights need about (parameters in billions) times (bits per weight) divided by 8, in GB.
- Use the size Ollama lists on the model page. It already includes overhead.
- On a 16 GB laptop, keep weights under about 9 GB.

## Verified tags (checked 2026-12-21, from ollama.com/library)

| Tag | Size | Notes |
|---|---|---|
| qwen3.5:9b | 6.6 to 7.6 GB | vision; good 16 GB pick |
| qwen3.5:27b | 17 to 20 GB | vision; Mac 32 GB |
| qwen3.5:35b | 22 GB | MoE |
| qwen3:8b | 5.2 GB | 16 GB pick |
| qwen3:30b | 19 GB | |
| qwen3-vl:8b | 6.2 GB | vision |
| qwen2.5-coder:7b | 4.7 GB | code |
| gemma3:4b | 3.4 GB | vision |
| gemma3:12b | 8.2 GB | vision; 16 GB pick |
| gemma3:27b | 17 GB | vision; Mac 32 GB |
| deepseek-r1:8b | 5.2 GB | reasoning |
| deepseek-r1:14b | 9.0 GB | reasoning |
| llama3.2:3b | 2.0 GB | small |
| phi4-mini | 2.5 GB | small |
| mistral-small3.2 | 15 GB | vision |

Bigger ones such as qwen3.5:122b (81 GB) need a larger machine than the Mac 32 GB target.

## Licences

- DeepSeek-R1 weights: MIT.
- Qwen-based distills: Apache 2.0.
- Gemma: Gemma Terms of Use.
- Others: not stated on the Ollama page. Read the model card before shipping.

## Benchmark script

`scripts/bench_voice.py` (on branch `claude/features-voice`) measures the voice stack on this machine:

- STT: faster-whisper or whisper.cpp (`whisper-cli`).
- LLM: the local Ollama HTTP API, tokens per second from `eval_count` and `eval_duration`.
- TTS: macOS `say`, or the kokoro package if it imports.

It skips any tool that is not installed, prints a table, and writes JSON. Run it like this:

```
python3 scripts/bench_voice.py --wav sample.wav --out bench.json
```

It makes no network calls except to a local Ollama. Use its JSON, not memory, when you compare models.

## Rules

- Pick a model by a test on the owner's own machine, not by a model card alone.
- Do not pull a model the owner has not asked for. Pulls are large.
- Report the RAM and the tokens per second you measured, with the model tag.
