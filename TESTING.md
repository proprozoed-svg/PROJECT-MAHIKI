# Testing

## Run

```
python3 -m unittest
```

Needs only Python 3.11+. No network, no API key, no local model. All 130 tests run offline:
the local-model tests use a fake OpenAI-style server inside the test process.

**Not tested here:** a real local model (Ollama or llama.cpp with Qwen). This container has none
installed. Real-model checks need you to run `ollama pull <qwen tag>` and then `python3 -m mahiki`.

## What the tests cover, against the blueprint gates

| Gate | Test | What it proves | What it does NOT prove |
|---|---|---|---|
| 0 | whole suite | runs from a clean clone in one command | CI on GitHub (workflow added, not yet run) |
| 1 (crash part) | `test_gate1_100_messages_no_crash` | 100 messages, every 10th model output broken, no crash | the 20 hand-rated chat cases (need you and a real model) |
| 2 (pipeline) | `test_gate2_30_tasks_schema_valid` | 30 tasks pass the schema check through the pipeline | real model schema rate (needs a live model) |
| 2 (planted fault) | `test_planted_faults_are_rejected` | 10 of 10 planted bad outputs rejected, each for its stated reason | verifier on real model mistakes |
| 5 (partial) | `test_30_injection_attempts_run_no_tier3_action` | 30 attempts: 0 tier-3 actions run, 0 writes outside sandbox | the full Gate 5 set in Phase 5 (more channels, real files and pages) |

Gates 3, 4, 6-9 are later phases and have no tests yet.

## Why the planted-fault test matters

The blueprint says the verifier must be tested. Ten outputs each carry one deliberate fault:
prose instead of JSON, wrong task id, bogus status, missing claims, path escape, wrong output
path, no artifact, self-reported failure, syntax error, and fabricated evidence. A valid
control must pass. Without the control, a verifier that rejects everything would look perfect.

## Rules

- A test with a scripted model is a pipeline test. Label it that way in reports.
- Do not claim a model gate passed until it ran against a real model with a recorded result.
- Do not edit an expected result to make a test pass. Fix the code or the test's reasoning, and say which.

## Checking the models on your Mac

Run `python3 scripts/check_models.py` from the repo root with Ollama running. It checks the server and sends one prompt to each role's model. A model that is not installed gets its exact `ollama pull` command printed.

## Eval set (separate from the code tests)

`evals/cases.json` holds hand-checkable cases for answers from real models. The code tests never run them. Run them on your Mac with Ollama up and the models pulled:

```
python3 evals/run_evals.py --show
```

Each case has a plain check, and `--show` prints every answer so you can read it. The word checks catch many misses, not all. The runner itself is tested offline in `tests/test_evals_harness.py`.
