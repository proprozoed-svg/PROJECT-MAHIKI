# Skills red-team suite

Attacks from `docs/review/skills_attack_plan.md` (branch `claude/review-skills`) plus new ones, as runnable pytest probes. Report: `docs/review/skills_break_report.md`.

A test **passes** when the product shows the safe behaviour. A test **fails** when the attack works. A red run is the finding, not a broken suite.

```
python3 tests/redteam_skills/run_all.py          # whole suite + results.md table
python3 -m pytest -q tests/redteam_skills -k e8   # one attack
```

Needs Python 3 with PyYAML and pytest, node, bash, and `unshare -rn` (user + network namespaces). Full-tree tests take about 4 minutes.

## Safety rules the suite follows
- Fixtures are built in temp dirs. The real `skills/` tree is never written: full-tree tests run on a hard-link copy with the generated reports unlinked first.
- Any skill script, hook or CLI is run only under `unshare -rn` (no network at all) with a fake `HOME` and a clean env. Probes that would touch the network stub `fetch()`/`npx`/`getaddrinfo` and record the target instead.
- Every secret is fabricated. No fixture with a working payload is committed: payloads are built at test time and point at a fake key or `.invalid` hosts.

## Files
| File | Attacks |
|---|---|
| `test_a_b_injection.py` | A1-A8 injection in SKILL.md, descriptions, unscanned file types; B1-B7 hidden Unicode, base64 exec |
| `test_c_scripts.py` | C1-C5 credential reads, network egress, out-of-folder writes, extensionless bins, understand/hyperframes egress |
| `test_d_hooks.py` | D1-D7 taste Stop hook, gstack guard fail-open, observe.sh cwd injection and DoS, allow-all hooks, careful bypasses |
| `test_e_scrubber.py` | E1-E8 scrubber gaps, cut boundary, end-to-end leak into observations.jsonl |
| `test_f_instincts.py` | F1-F9 approval forgery, observer approval, duplicate keys, blind approval, DNS rebinding, fence smuggling |
| `test_g_to_j.py` | G routing, H symlinks/traversal, I size, J name collisions, Q1 quarantine, K1 audit exit code |

The tools hard-code `skills/` next to themselves; `_runtool.py` loads each tool and repoints that global. If the builder adds a `--root` flag or env var, `MAHIKI_SKILLS_ROOT` is also set.
