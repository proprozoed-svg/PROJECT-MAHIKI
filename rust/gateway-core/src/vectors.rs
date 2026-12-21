//! Runners for the shared vector files. Used by the tests and by the `mahiki-gate` CLI.

use std::collections::BTreeSet;
use crate::json::Json;
use crate::limits::{self, Admit, LimitState};
use crate::policy::{policy_decide, quiet_paused, PolicyRules, PolicyState, QuietHours};
use crate::policy_file::{parse_policy_file, KNOWN_TOOLS, MAX_POLICY_BYTES};
use crate::{decide, Call, Grant, Policy, Registry};

/// One vector's outcome. `ok` is false when Rust and the vector disagree.
#[derive(Debug, Clone)]
pub struct CaseResult {
    pub id: String,
    pub got: String,
    pub want: String,
    pub ok: bool,
}

fn set(v: Option<&Json>) -> BTreeSet<String> {
    v.and_then(|a| a.as_array())
        .map(|a| a.iter().filter_map(|s| s.as_str().map(str::to_string)).collect())
        .unwrap_or_default()
}

fn tiers(v: Option<&Json>) -> BTreeSet<u8> {
    v.and_then(|a| a.as_array())
        .map(|a| a.iter().filter_map(|t| t.num_value().map(|n| n as u8)).collect())
        .unwrap_or_default()
}

fn str_of(v: &Json, key: &str) -> String {
    v.get(key).and_then(|s| s.as_str()).unwrap_or_default().to_string()
}

/// tests/vectors/gateway_decisions.json
pub fn run_gateway(doc: &Json) -> Vec<CaseResult> {
    let mut registry = Registry::new();
    if let Some(Json::Obj(tools)) = doc.get("registry") {
        for (name, spec) in tools {
            let tier = spec.get("tier").and_then(|t| t.num_value()).unwrap_or(0.0) as u8;
            let handler = spec.get("handler").and_then(|h| h.as_bool()).unwrap_or(false);
            registry.register(name, tier, handler).expect("registry vector");
        }
    }
    let cases = doc.get("cases").and_then(|c| c.as_array()).cloned().unwrap_or_default();
    cases
        .iter()
        .map(|case| {
            let policy = match case.get("policy") {
                None | Some(Json::Null) => None,
                Some(p) if p.get("invalid").and_then(|b| b.as_bool()) == Some(true) => {
                    Some(Policy { invalid: true, ..Policy::default() })
                }
                Some(p) => Some(Policy {
                    invalid: false,
                    deny_tools: set(p.get("deny_tools")),
                    ask_tools: set(p.get("ask_tools")),
                    ask_tiers: tiers(p.get("ask_tiers")),
                }),
            };
            let flag = |k: &str| case.get(k).and_then(|b| b.as_bool()).unwrap_or(false);
            let call = Call {
                tool: str_of(case, "tool"),
                grant: Grant::new(set(case.get("grant"))),
                policy,
                kill_switch: flag("kill_switch"),
                dry_run: flag("dry_run"),
                approved: flag("approved"),
                require_approval: set(case.get("require_approval")),
            };
            let got = decide(&registry, &call);
            let expect = case.get("expect").cloned().unwrap_or(Json::Null);
            let want_kind = str_of(&expect, "decision");
            let want_reason = str_of(&expect, "reason");
            let ok = got.kind.as_str() == want_kind && got.reason == want_reason;
            CaseResult {
                id: str_of(case, "id"),
                got: format!("{} / {}", got.kind.as_str(), got.reason),
                want: format!("{want_kind} / {want_reason}"),
                ok,
            }
        })
        .collect()
}

/// tests/vectors/policy_decisions.json. The policy text is validated by the Rust validator.
pub fn run_policy_decisions(doc: &Json) -> Vec<CaseResult> {
    let cases = doc.get("cases").and_then(|c| c.as_array()).cloned().unwrap_or_default();
    cases
        .iter()
        .map(|case| {
            let state = match case.get("policy_text").and_then(|t| t.as_str()) {
                None => PolicyState::Valid(PolicyRules::default()),
                Some(text) => match parse_policy_file(text) {
                    Ok(rules) => PolicyState::Valid(rules),
                    Err(_) => PolicyState::Invalid,
                },
            };
            let tool = str_of(case, "tool");
            let tier = case.get("tier").and_then(|t| t.num_value()).unwrap_or(0.0) as u8;
            let now = case.get("now_epoch").and_then(|t| t.num_value()).unwrap_or(0.0) as i64;
            let expect = case.get("expect").cloned().unwrap_or(Json::Null);
            let got = policy_decide(&state, &tool, tier);
            let paused = quiet_paused(&state, now);
            let want_paused = expect.get("quiet_paused").and_then(|b| b.as_bool()).unwrap_or(false);
            let valid_ok = matches!(state, PolicyState::Valid(_)) == expect.get("valid").and_then(|b| b.as_bool()).unwrap_or(false);
            let ok = got.kind.as_str() == str_of(&expect, "decision")
                && got.reason == str_of(&expect, "reason")
                && paused == want_paused
                && valid_ok;
            CaseResult {
                id: str_of(case, "id"),
                got: format!("{} / {:?} / paused={paused}", got.kind.as_str(), got.reason),
                want: format!("{} / {:?} / paused={want_paused}", str_of(&expect, "decision"), str_of(&expect, "reason")),
                ok,
            }
        })
        .collect()
}

/// tests/vectors/policy_file_validation.json: accept or reject, exact message, and the parsed rules.
pub fn run_policy_file(doc: &Json) -> Vec<CaseResult> {
    let mut out = Vec::new();
    let known: Vec<&str> = doc.get("known_tools").and_then(|k| k.as_array()).map(|a| {
        a.iter().filter_map(|t| t.as_str()).collect()
    }).unwrap_or_default();
    let mut want_known = KNOWN_TOOLS.to_vec();
    want_known.sort();
    let mut have_known = known.clone();
    have_known.sort();
    out.push(CaseResult {
        id: "known-tools-match-risk-tier".into(),
        got: format!("{} tools", KNOWN_TOOLS.len()),
        want: format!("{} tools", known.len()),
        ok: want_known == have_known,
    });
    let max_ok = doc.get("max_bytes").and_then(|m| m.num_value()) == Some(MAX_POLICY_BYTES as f64);
    out.push(CaseResult {
        id: "max-bytes-matches".into(),
        got: MAX_POLICY_BYTES.to_string(),
        want: format!("{:?}", doc.get("max_bytes").and_then(|m| m.num_value())),
        ok: max_ok,
    });
    let cases = doc.get("cases").and_then(|c| c.as_array()).cloned().unwrap_or_default();
    for case in &cases {
        let id = str_of(case, "id");
        let text = str_of(case, "text");
        let expect = case.get("expect").cloned().unwrap_or(Json::Null);
        let want_valid = expect.get("valid").and_then(|v| v.as_bool()).unwrap_or(false);
        match parse_policy_file(&text) {
            Ok(rules) => {
                let mut ok = want_valid && expect.get("error").map_or(true, |e| *e == Json::Null);
                let want = expect.get("rules").cloned().unwrap_or(Json::Null);
                let got_quiet = rules.quiet.as_ref().map(|q: &QuietHours| {
                    (q.start, q.end, q.zone.to_string())
                });
                let want_quiet = match want.get("quiet") {
                    None | Some(Json::Null) => None,
                    Some(q) => Some((
                        q.get("start").and_then(|n| n.num_value()).unwrap_or(-1.0) as u32,
                        q.get("end").and_then(|n| n.num_value()).unwrap_or(-1.0) as u32,
                        str_of(q, "timezone"),
                    )),
                };
                ok &= got_quiet == want_quiet;
                ok &= set(want.get("deny_tools")) == rules.deny_tools;
                ok &= set(want.get("ask_tools")) == rules.ask_tools;
                ok &= tiers(want.get("ask_tiers")) == rules.ask_tiers;
                out.push(CaseResult { id, got: "valid".into(), want: "valid".into(), ok });
            }
            Err(msg) => {
                let want_err = expect.get("error").and_then(|e| e.as_str()).unwrap_or("").to_string();
                out.push(CaseResult {
                    id,
                    got: msg.clone(),
                    want: want_err.clone(),
                    ok: !want_valid && msg == want_err,
                });
            }
        }
    }
    out
}

/// tests/vectors/rate_limits.json: each case is a sequence of admit steps from an empty state.
pub fn run_rate_limits(doc: &Json) -> Vec<CaseResult> {
    let cases = doc.get("cases").and_then(|c| c.as_array()).cloned().unwrap_or_default();
    cases
        .iter()
        .map(|case| {
            let steps = case.get("steps").and_then(|s| s.as_array()).cloned().unwrap_or_default();
            let expects = case.get("expect").and_then(|e| e.as_array()).cloned().unwrap_or_default();
            let mut state = LimitState::default();
            let mut got = Vec::new();
            let mut ok = steps.len() == expects.len();
            for (n, step) in steps.iter().enumerate() {
                let tool = str_of(step, "tool");
                let tier = step.get("tier").and_then(|t| t.num_value()).unwrap_or(0.0) as u8;
                let now = step.get("now").and_then(|t| t.num_value()).unwrap_or(0.0);
                let (decision, next) = limits::admit(&state, &tool, tier, now);
                state = next;
                let (allowed, message) = match &decision {
                    Admit::Allowed => (true, None),
                    Admit::Refused(m) => (false, Some(m.clone())),
                };
                if let Some(want) = expects.get(n) {
                    let want_allowed = want.get("allowed").and_then(|b| b.as_bool()) == Some(true);
                    let want_msg = want.get("message").and_then(|m| m.as_str()).map(str::to_string);
                    ok &= allowed == want_allowed && message == want_msg;
                }
                got.push(if allowed { "allow".to_string() } else { message.unwrap_or_default() });
            }
            CaseResult {
                id: str_of(case, "id"),
                got: format!("{} steps, last: {}", got.len(), got.last().cloned().unwrap_or_default()),
                want: format!("{} steps", expects.len()),
                ok,
            }
        })
        .collect()
}

