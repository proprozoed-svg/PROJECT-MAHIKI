//! Owner policy evaluation: deny, ask and quiet hours. Mirrors `PolicyEngine.decide` and
//! `PolicyEngine.quiet_now` in mahiki/policy.py (PR #16). Parsing and validating the JSON file is NOT
//! here: the caller hands in an already-validated rule set, or `Invalid`.

use std::collections::BTreeSet;

use chrono::{DateTime, Timelike};
use chrono_tz::Tz;

use crate::{Decision, Kind, INVALID_POLICY_REASON, POLICY_ASK_REASON};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct QuietHours {
    /// Minutes after local midnight, inclusive.
    pub start: u32,
    /// Minutes after local midnight, exclusive.
    pub end: u32,
    pub zone: Tz,
}

impl QuietHours {
    /// True when `epoch_secs` falls inside the window in the window's own zone.
    /// A start later than the end crosses midnight, as in the Python code.
    pub fn active_at(&self, epoch_secs: i64) -> bool {
        let local = match DateTime::from_timestamp(epoch_secs, 0) {
            Some(utc) => utc.with_timezone(&self.zone),
            None => return false,
        };
        let minute = local.hour() * 60 + local.minute();
        if self.start < self.end {
            self.start <= minute && minute < self.end
        } else {
            minute >= self.start || minute < self.end
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct PolicyRules {
    pub deny_tools: BTreeSet<String>,
    pub ask_tools: BTreeSet<String>,
    pub ask_tiers: BTreeSet<u8>,
    pub quiet: Option<QuietHours>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PolicyState {
    /// policy.json is present but invalid: only reads run, background steps pause.
    Invalid,
    Valid(PolicyRules),
}

/// Deny and ask rules for one tool. An allow has an empty reason, as in the Python code.
pub fn policy_decide(state: &PolicyState, tool: &str, tier: u8) -> Decision {
    let rules = match state {
        PolicyState::Invalid => {
            return if tier == 0 {
                Decision { kind: Kind::Allow, reason: String::new() }
            } else {
                Decision { kind: Kind::Deny, reason: INVALID_POLICY_REASON.to_string() }
            };
        }
        PolicyState::Valid(rules) => rules,
    };
    if rules.deny_tools.contains(tool) {
        return Decision { kind: Kind::Deny, reason: format!("policy: {tool} is not allowed for this user") };
    }
    if rules.ask_tools.contains(tool) || rules.ask_tiers.contains(&tier) {
        return Decision { kind: Kind::Ask, reason: POLICY_ASK_REASON.to_string() };
    }
    Decision { kind: Kind::Allow, reason: String::new() }
}

/// True when background steps for this user must not start at `now_epoch`.
pub fn quiet_paused(state: &PolicyState, now_epoch: i64) -> bool {
    match state {
        PolicyState::Invalid => true,
        PolicyState::Valid(rules) => match &rules.quiet {
            None => false,
            Some(q) => q.active_at(now_epoch),
        },
    }
}
