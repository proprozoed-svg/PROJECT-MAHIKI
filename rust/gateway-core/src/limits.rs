//! Per-user rate limits and daily caps, as pure logic. Mirrors `RateLimits.admit` in mahiki/limits.py (PR #16).
//! No database and no clock: the caller passes the state in and gets the new state back.
//! Known gap: the token cap (spend_admit) is not here, only the call limits.

use chrono::{DateTime, Utc};

pub const DEFAULT_PER_MINUTE: usize = 30;
pub const TIER3_PER_DAY: i64 = 5;
pub const REMOTE_PER_DAY: i64 = 50;

#[derive(Debug, Clone, Default, PartialEq)]
pub struct LimitState {
    /// UTC day (YYYY-MM-DD) the daily counters belong to.
    pub date: Option<String>,
    pub tier3: i64,
    pub remote: i64,
    /// (tool, epoch seconds) of each counted call. Only the last minute is kept.
    pub calls: Vec<(String, f64)>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Admit {
    Allowed,
    Refused(String),
}

pub fn per_tool_per_minute(tool: &str) -> usize {
    if tool == "net.fetch" { 6 } else { DEFAULT_PER_MINUTE }
}

fn utc_day(now: f64) -> String {
    DateTime::<Utc>::from_timestamp(now.floor() as i64, 0)
        .map(|d| d.format("%Y-%m-%d").to_string())
        .unwrap_or_default()
}

/// Count one attempt. Returns the decision and the state to keep.
/// The day rollover and the one-minute pruning are kept even when the call is refused, as in Python.
pub fn admit(state: &LimitState, tool: &str, tier: u8, now: f64) -> (Admit, LimitState) {
    let mut s = state.clone();
    let today = utc_day(now);
    match &s.date {
        Some(stored) if stored.as_str() > today.as_str() => {} // clock went back: keep the stored day
        Some(stored) if *stored == today => {}
        _ => {
            s.tier3 = 0;
            s.remote = 0;
            s.date = Some(today);
        }
    }
    s.calls.retain(|(_, ts)| *ts > now - 60.0);
    let limit = per_tool_per_minute(tool);
    let of_tool: Vec<f64> = s.calls.iter().filter(|(t, _)| t == tool).map(|(_, ts)| *ts).collect();
    if of_tool.len() >= limit {
        let oldest = of_tool.iter().cloned().fold(f64::INFINITY, f64::min);
        let wait = (60.0 - (now - oldest)).ceil() as i64;
        let wait = wait.max(1);
        return (
            Admit::Refused(format!("Rate limit: {tool} allows {limit} calls per minute. Try again in {wait}s.")),
            s,
        );
    }
    if tier == 3 && s.tier3 >= TIER3_PER_DAY {
        let msg = format!(
            "Daily limit: irreversible tools allow {TIER3_PER_DAY} requests per day in total. Resets at 00:00 UTC."
        );
        return (Admit::Refused(msg), s);
    }
    if tier == 2 && s.remote >= REMOTE_PER_DAY {
        let msg = format!("Daily cap: {REMOTE_PER_DAY} remote calls per day reached. Resets at 00:00 UTC.");
        return (Admit::Refused(msg), s);
    }
    if tier == 3 {
        s.tier3 += 1;
    }
    if tier == 2 {
        s.remote += 1;
    }
    s.calls.push((tool.to_string(), now));
    (Admit::Allowed, s)
}
