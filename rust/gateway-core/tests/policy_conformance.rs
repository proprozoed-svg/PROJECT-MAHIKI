//! Runs tests/vectors/policy_decisions.json (generated from the real mahiki/policy.py, PR #16).
//! The JSON is parsed here only to build rule sets. An invalid file is taken as `valid: false` from
//! the vector: this crate does not re-validate JSON, so that part is checked by Python only.

use gateway_core::policy::{policy_decide, quiet_paused, PolicyRules, PolicyState, QuietHours};
use std::collections::BTreeSet;
use std::str::FromStr;

const VECTORS: &str = include_str!("../../../tests/vectors/policy_decisions.json");

fn hhmm(s: &str) -> u32 {
    let (h, m) = s.split_once(':').expect("HH:MM");
    h.parse::<u32>().unwrap() * 60 + m.parse::<u32>().unwrap()
}

fn strings(v: Option<&serde_json::Value>) -> BTreeSet<String> {
    v.and_then(|a| a.as_array())
        .map(|a| a.iter().map(|s| s.as_str().unwrap().to_string()).collect())
        .unwrap_or_default()
}

fn state_from(text: &serde_json::Value, valid: bool) -> PolicyState {
    if !valid {
        return PolicyState::Invalid;
    }
    if text.is_null() {
        return PolicyState::Valid(PolicyRules::default());
    }
    let doc: serde_json::Value = serde_json::from_str(text.as_str().unwrap()).expect("valid JSON");
    let quiet = doc.get("quiet_hours").map(|q| QuietHours {
        start: hhmm(q["start"].as_str().unwrap()),
        end: hhmm(q["end"].as_str().unwrap()),
        zone: chrono_tz::Tz::from_str(q["timezone"].as_str().unwrap()).expect("zone"),
    });
    PolicyState::Valid(PolicyRules {
        deny_tools: strings(doc.get("deny_tools")),
        ask_tools: strings(doc.get("ask_tools")),
        ask_tiers: doc
            .get("ask_tiers")
            .and_then(|a| a.as_array())
            .map(|a| a.iter().map(|t| t.as_u64().unwrap() as u8).collect())
            .unwrap_or_default(),
        quiet,
    })
}

#[test]
fn rust_matches_python_policy_vectors() {
    let doc: serde_json::Value = serde_json::from_str(VECTORS).expect("valid JSON");
    let cases = doc["cases"].as_array().expect("cases");
    let mut failures = Vec::new();
    let (mut quiet_checks, mut paused_checks) = (0, 0);

    for case in cases {
        let id = case["id"].as_str().unwrap();
        let expect = &case["expect"];
        let state = state_from(&case["policy_text"], expect["valid"].as_bool().unwrap());
        let tool = case["tool"].as_str().unwrap();
        let tier = case["tier"].as_u64().unwrap() as u8;
        let now = case["now_epoch"].as_i64().unwrap();

        let got = policy_decide(&state, tool, tier);
        let want_kind = expect["decision"].as_str().unwrap();
        let want_reason = expect["reason"].as_str().unwrap();
        if got.kind.as_str() != want_kind || got.reason != want_reason {
            failures.push(format!("{id}: decide want {want_kind}/{want_reason:?}, got {}/{:?}", got.kind.as_str(), got.reason));
        }
        let paused = quiet_paused(&state, now);
        if id.starts_with("quiet-") {
            quiet_checks += 1;
            if paused { paused_checks += 1; }
        }
        if paused != expect["quiet_paused"].as_bool().unwrap() {
            failures.push(format!("{id}: quiet_paused want {}, got {paused}", expect["quiet_paused"]));
        }
    }
    assert!(failures.is_empty(), "mismatches:\n{}", failures.join("\n"));
    println!("rust: {} policy vectors passed ({} quiet-hour checks, {} paused)", cases.len(), quiet_checks, paused_checks);
}
