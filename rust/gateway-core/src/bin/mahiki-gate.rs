//! mahiki-gate: ad-hoc checks of the gateway decision.
//!
//!   mahiki-gate decide --vector FILE [--case ID] [--verbose]
//!
//! FILE is a gateway vector file (tests/vectors/gateway_decisions.json). Every case is decided and
//! compared with its expected answer. Prints one line per case with --verbose, or only failures and a summary.
//! Exit status: 0 all pass, 1 some case differs, 2 usage or read error.

use std::process::ExitCode;

use gateway_core::json;
use gateway_core::vectors::run_gateway;

fn usage() -> ExitCode {
    eprintln!("usage: mahiki-gate decide --vector FILE [--case ID] [--verbose]");
    ExitCode::from(2)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) != Some("decide") {
        return usage();
    }
    let mut file: Option<String> = None;
    let mut only: Option<String> = None;
    let mut verbose = false;
    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--vector" => {
                i += 1;
                file = args.get(i).cloned();
            }
            "--case" => {
                i += 1;
                only = args.get(i).cloned();
            }
            "--verbose" => verbose = true,
            _ => return usage(),
        }
        i += 1;
    }
    let Some(file) = file else { return usage() };
    let text = match std::fs::read_to_string(&file) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("cannot read {file}: {e}");
            return ExitCode::from(2);
        }
    };
    let doc = match json::parse(&text) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{file} is not valid JSON: {e:?}");
            return ExitCode::from(2);
        }
    };
    let results = run_gateway(&doc);
    let mut shown = 0;
    let mut failed = 0;
    for r in results.iter().filter(|r| only.as_deref().map_or(true, |id| id == r.id)) {
        shown += 1;
        if !r.ok {
            failed += 1;
        }
        if verbose || !r.ok {
            let tag = if r.ok { "PASS" } else { "FAIL" };
            println!("{tag} {}: got {} | want {}", r.id, r.got, r.want);
        }
    }
    println!("{} cases, {} passed, {} failed", shown, shown - failed, failed);
    if shown == 0 {
        return usage();
    }
    if failed == 0 { ExitCode::SUCCESS } else { ExitCode::from(1) }
}
