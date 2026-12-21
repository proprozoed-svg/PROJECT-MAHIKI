//! Per-user rate limits, daily caps and the daily token cap, as pure logic.
//! Mirrors `RateLimits` in mahiki/limits.py (PR #16): admit, spend_admit, spend_settle, tokens_used_today.
//! No database and no clock: the caller passes the state and the time in, and gets the new state back.
//! The state is returned even on a refusal, because Python commits the day rollover and the pruning then too.

use chrono::{DateTime, Utc};

pub const DEFAULT_PER_MINUTE: usize = 30;
pub const TIER3_PER_DAY: i64 = 5;
pub const REMOTE_PER_DAY: i64 = 50;
pub const TOKENS_PER_DAY: i64 = 200_000;

#[derive(Debug, Clone, Default, PartialEq)]
pub struct LimitState {
    /// UTC day (YYYY-MM-DD) the daily counters belong to.
    pub date: Option<String>,
    pub tier3: i64,
    pub remote: i64,
    pub tokens: i64,
    /// (tool, epoch seconds) of each counted call. Only the last minute is kept.
    pub calls: Vec<(String, f64)>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Admit {
    Allowed,
    Refused(String),
}

/// A token reservation: the day it was taken on, and the amount.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reservation {
    pub date: String,
    pub amount: i64,
}

pub fn per_tool_per_minute(tool: &str) -> usize {
    if tool == "net.fetch" { 6 } else { DEFAULT_PER_MINUTE }
}

fn utc_day(now: f64) -> String {
    DateTime::<Utc>::from_timestamp(now.floor() as i64, 0)
        .map(|d| d.format("%Y-%m-%d").to_string())
        .unwrap_or_default()
}

/// The start-of-day rule from `_today`. A stored day later than today is kept (the clock went back).
/// Any other day starts fresh: tier-3, remote and token counters go to zero. Returns the effective day.
fn roll(s: &mut LimitState, now: f64) -> String {
    let today = utc_day(now);
    if let Some(stored) = s.date.clone() {
        if stored > today {
            return stored;
        }
        if stored == today {
            return today;
        }
    }
    s.tier3 = 0;
    s.remote = 0;
    s.tokens = 0;
    s.date = Some(today.clone());
    today
}

/// Count one attempt. Returns the decision and the state to keep.
pub fn admit(state: &LimitState, tool: &str, tier: u8, now: f64) -> (Admit, LimitState) {
    let mut s = state.clone();
    roll(&mut s, now);
    s.calls.retain(|(_, ts)| *ts > now - 60.0);
    let limit = per_tool_per_minute(tool);
    let of_tool: Vec<f64> = s.calls.iter().filter(|(t, _)| t == tool).map(|(_, ts)| *ts).collect();
    if of_tool.len() >= limit {
        let oldest = of_tool.iter().cloned().fold(f64::INFINITY, f64::min);
        let wait = ((60.0 - (now - oldest)).ceil() as i64).max(1);
        let msg = format!("Rate limit: {tool} allows {limit} calls per minute. Try again in {wait}s.");
        return (Admit::Refused(msg), s);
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

/// Reserve `estimate` tokens for one cloud call, or refuse when it would pass TOKENS_PER_DAY.
pub fn spend_admit(state: &LimitState, estimate: i64, now: f64) -> (Result<Reservation, String>, LimitState) {
    let mut s = state.clone();
    let day = roll(&mut s, now);
    let used = s.tokens;
    if used + estimate > TOKENS_PER_DAY {
        let left = (TOKENS_PER_DAY - used).max(0);
        let msg = format!(
            "Daily token cap: {TOKENS_PER_DAY} tokens per day. This call needs about {estimate} and {left} are left. Resets at 00:00 UTC."
        );
        return (Err(msg), s);
    }
    s.tokens = (s.tokens + estimate).max(0);
    (Ok(Reservation { date: day, amount: estimate }), s)
}

/// Replace a reservation with the tokens the call really used. A reservation from an earlier day counts as zero.
pub fn spend_settle(state: &LimitState, held: &Reservation, actual: i64, now: f64) -> LimitState {
    let mut s = state.clone();
    let day = roll(&mut s, now);
    let reserved = if held.date == day { held.amount } else { 0 };
    let change = actual.max(0) - reserved;
    s.tokens = (s.tokens + change).max(0);
    s
}

/// Tokens counted for today. Starts a new day first when needed.
pub fn tokens_used(state: &LimitState, now: f64) -> (i64, LimitState) {
    let mut s = state.clone();
    roll(&mut s, now);
    let used = s.tokens;
    (used, s)
}
