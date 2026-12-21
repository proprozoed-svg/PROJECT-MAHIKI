//! Runs every shared vector file through the Rust code. The expected answers come from Python:
//!   gateway_decisions.json          mahiki/gateway_decision.py (spec)
//!   policy_decisions.json           mahiki/policy.py PolicyEngine (PR #16)
//!   policy_file_validation.json     mahiki/policy.py parse() (PR #16)
//!   rate_limits.json                mahiki/limits.py RateLimits.admit (PR #16)

use gateway_core::json;
use gateway_core::vectors::{run_gateway, run_policy_decisions, run_policy_file, run_rate_limits, CaseResult};

const GATEWAY: &str = include_str!("../../../tests/vectors/gateway_decisions.json");
const POLICY: &str = include_str!("../../../tests/vectors/policy_decisions.json");
const FILE: &str = include_str!("../../../tests/vectors/policy_file_validation.json");
const LIMITS: &str = include_str!("../../../tests/vectors/rate_limits.json");

fn check(name: &str, results: Vec<CaseResult>, min: usize) {
    let bad: Vec<String> = results
        .iter()
        .filter(|r| !r.ok)
        .map(|r| format!("{}: want {:?}, got {:?}", r.id, r.want, r.got))
        .collect();
    assert!(results.len() >= min, "{name}: only {} vectors", results.len());
    assert!(bad.is_empty(), "{name} mismatches:\n{}", bad.join("\n"));
    println!("rust: {name}: {} of {} passed", results.len(), results.len());
}

fn doc(text: &str) -> json::Json {
    json::parse(text).expect("vector file is valid JSON")
}

#[test]
fn gateway_decisions() {
    check("gateway_decisions", run_gateway(&doc(GATEWAY)), 40);
}

#[test]
fn policy_decisions() {
    check("policy_decisions", run_policy_decisions(&doc(POLICY)), 60);
}

#[test]
fn policy_file_validation() {
    check("policy_file_validation", run_policy_file(&doc(FILE)), 66);
}

#[test]
fn rate_limits() {
    check("rate_limits", run_rate_limits(&doc(LIMITS)), 22);
}

#[test]
fn cli_gateway_vectors_exit_zero() {
    // The CLI binary is built by cargo for integration tests of the same package.
    let bin = env!("CARGO_BIN_EXE_mahiki-gate");
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tests/vectors/gateway_decisions.json");
    let out = std::process::Command::new(bin).args(["decide", "--vector", path]).output().expect("run cli");
    let text = String::from_utf8_lossy(&out.stdout);
    assert!(out.status.success(), "cli failed: {text}");
    assert!(text.contains("42 cases, 42 passed, 0 failed"), "{text}");
}
