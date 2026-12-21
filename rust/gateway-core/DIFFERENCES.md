# Gateway: spec vs Python today (no Python code changed in this spike)

The spec (`mahiki/gateway_decision.py`, `rust/gateway-core`) wins, per the coordinator's decision.
Each row says what Python does today and the exact change that would align it. Nothing below is applied yet.

| # | Topic | Spec (wins) | Python today | Change that aligns Python |
|---|-------|-------------|--------------|---------------------------|
| 1 | Kill switch | Deny every call when engaged, first check | Lives in `service.py` (`kill_status`), not in `gateway.py` call path | Pass a `kill_check` callable into `ToolGateway`; first line of `_authorize_and_run`: `if kill_check and kill_check(): raise Denied("kill switch is engaged")` |
| 2 | Dry run | `dry_run` for tiers 1-3: nothing runs, no approval asked | No gateway-level dry run. `fs.write` and `fs.delete` execute. Only desktop `app.open` has dry run | Add `dry_run` to `ToolGateway`; after the handler check, if `dry_run and tier >= 1`, audit `dry_run` and return without `_run`. Desktop keeps its own flag |
| 3 | No handler, tier 3 | Deny up front, no question asked | Asks the approver first, then fails in `_run` with "no handler registered" | Move the handler check above the approval block. Use "network tools are not enabled yet" for tier 2, "no handler registered for this tool" otherwise |
| 4 | Grant | Fixed at creation, no setter | `call(task_id, tool, args, allowed)` takes the set on every call | Take `grant` in `ToolGateway.__init__` as a frozenset. Callers in `background.py` and `core.py` pass it once per task |
| 5 | Egress (`net.fetch`) | Needs a handler in the registry (`has_handler: true`) | Counts as handled when `egress` is set (`net_fetch` flag), without a handler | Representation only: the Rust registry sets `has_handler` true when egress is configured. No Python change |
| 6 | Rate limits | No step (spec has no limits) | `limits.admit` runs after the policy and before approval | Add a `limit_exceeded: Option<String>` input and a step between no-handler and dry run, or leave limits out of the core on purpose. Decide which |
| 7 | Hooks | No step | Hooks run after the allow-list and before policy | Add a `hook_denial: Option<String>` input at the same position, or leave hooks out of the core |
| 8 | Policy after approval | One decision per call | Re-runs `policy.decide` after the approver says yes (TOCTOU guard) | Keep it. The caller must recompute the decision after approval. Document that in the Rust API |
| 9 | Reason text | Fixed strings (vectors check them exactly) | Approval exceptions use other wording ("no answer means deny") | Decision kind matches. Either align the strings or compare kinds only. Recommend aligning the strings |
| 10 | Quiet hours | Not in the call decision. Separate `quiet_paused` | Checked in `background.py` before a step starts | No change. Keep the split |
| 11 | Invalid policy, tier 0 | Allow, reason "allowed" | Allow, reason "" from `PolicyEngine.decide` | Same kind. Reason differs by design (policy layer vs gateway layer) |

## Mismatches found by running the vectors
- None between the two languages: 42 decision vectors and 62 policy vectors pass in both.
- Policy vectors are generated from the real `policy.py` (PR #16). Rust now validates policy.json itself and matches all 65 validation cases, including lone surrogates and the 8,192-level nesting case.
- Rate limits: the Rust token cap (spend_admit, spend_settle, tokens_used) matches `limits.py` on 22 step sequences. The day rollover resets the token counter too, as Python does.
