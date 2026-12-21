//! Decision core of the Mahiki tool gateway. Spike only: no I/O, no tool execution, no network.
//!
//! Must match `mahiki/gateway_decision.py` on every case in `tests/vectors/gateway_decisions.json`.
//! Checks run in this order, and the first one that fires wins:
//!   1. kill switch engaged            -> deny
//!   2. tool not in the registry       -> deny (unknown tool)
//!   3. tool not on the grant          -> deny (allow-list)
//!   4. invalid policy                 -> tier 0 allowed, any higher tier denied
//!   5. policy deny_tools              -> deny
//!   6. no handler registered          -> deny
//!   7. dry run, tiers 1-3             -> dry_run
//!   8. approval needed and missing    -> ask
//!   9. otherwise                      -> allow

use std::collections::{BTreeSet, HashMap};

pub mod json;
pub mod limits;
pub mod policy;
pub mod policy_file;
pub mod vectors;

pub const KILL_REASON: &str = "kill switch is engaged";
pub const UNKNOWN_REASON: &str = "unknown tool";
pub const GRANT_REASON: &str = "not on this task's allow-list";
pub const INVALID_POLICY_REASON: &str = "policy.json is invalid, so only reads run until it is fixed";
pub const NO_HANDLER_REASON: &str = "no handler registered for this tool";
pub const NETWORK_REASON: &str = "network tools are not enabled yet";
pub const DRY_RUN_REASON: &str = "dry run: nothing was executed";
pub const TIER3_ASK_REASON: &str = "tier 3 needs an explicit approval";
pub const REQUIRE_ASK_REASON: &str = "this tool needs an explicit approval for this run";
pub const POLICY_ASK_REASON: &str = "policy asks for your approval for this";
pub const ALLOW_REASON: &str = "allowed";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Allow,
    DryRun,
    Ask,
    Deny,
}

impl Kind {
    pub fn as_str(self) -> &'static str {
        match self {
            Kind::Allow => "allow",
            Kind::DryRun => "dry_run",
            Kind::Ask => "ask",
            Kind::Deny => "deny",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Decision {
    pub kind: Kind,
    pub reason: String,
}

fn decision(kind: Kind, reason: &str) -> Decision {
    Decision { kind, reason: reason.to_string() }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Tool {
    pub name: String,
    /// 0 read, 1 sandbox write, 2 network or desktop action, 3 irreversible.
    pub tier: u8,
    pub has_handler: bool,
}

#[derive(Debug, PartialEq, Eq)]
pub enum RegistryError {
    TierOutOfRange(u8),
    AlreadyRegistered(String),
}

/// Tools and their tiers. A name can be registered once; its tier can never change.
#[derive(Debug, Default)]
pub struct Registry {
    tools: HashMap<String, Tool>,
}

impl Registry {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn register(&mut self, name: &str, tier: u8, has_handler: bool) -> Result<(), RegistryError> {
        if tier > 3 {
            return Err(RegistryError::TierOutOfRange(tier));
        }
        if self.tools.contains_key(name) {
            return Err(RegistryError::AlreadyRegistered(name.to_string()));
        }
        self.tools.insert(
            name.to_string(),
            Tool { name: name.to_string(), tier, has_handler },
        );
        Ok(())
    }

    pub fn get(&self, name: &str) -> Option<&Tool> {
        self.tools.get(name)
    }
}

/// The tools one task may use. Built once; there is no method that adds to it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Grant {
    allowed: BTreeSet<String>,
}

impl Grant {
    pub fn new<I, S>(tools: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        Grant { allowed: tools.into_iter().map(Into::into).collect() }
    }

    pub fn contains(&self, tool: &str) -> bool {
        self.allowed.contains(tool)
    }
}

/// The owner's rules, already validated by the policy parser.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Policy {
    pub invalid: bool,
    pub deny_tools: BTreeSet<String>,
    pub ask_tools: BTreeSet<String>,
    pub ask_tiers: BTreeSet<u8>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Call {
    pub tool: String,
    pub grant: Grant,
    pub policy: Option<Policy>,
    pub kill_switch: bool,
    pub dry_run: bool,
    /// An approval for this exact action already exists.
    pub approved: bool,
    pub require_approval: BTreeSet<String>,
}

/// Decide one call. Pure: runs nothing.
pub fn decide(registry: &Registry, call: &Call) -> Decision {
    if call.kill_switch {
        return decision(Kind::Deny, KILL_REASON);
    }
    let tool = match registry.get(&call.tool) {
        Some(t) => t,
        None => return decision(Kind::Deny, UNKNOWN_REASON),
    };
    if !call.grant.contains(&call.tool) {
        return decision(Kind::Deny, GRANT_REASON);
    }
    if let Some(policy) = &call.policy {
        if policy.invalid {
            return if tool.tier == 0 {
                decision(Kind::Allow, ALLOW_REASON)
            } else {
                decision(Kind::Deny, INVALID_POLICY_REASON)
            };
        }
        if policy.deny_tools.contains(&call.tool) {
            return Decision {
                kind: Kind::Deny,
                reason: format!("policy: {} is not allowed for this user", call.tool),
            };
        }
    }
    if !tool.has_handler {
        let reason = if tool.tier == 2 { NETWORK_REASON } else { NO_HANDLER_REASON };
        return decision(Kind::Deny, reason);
    }
    if tool.tier >= 1 && call.dry_run {
        return decision(Kind::DryRun, DRY_RUN_REASON);
    }
    if tool.tier == 3 {
        if !call.approved {
            return decision(Kind::Ask, TIER3_ASK_REASON);
        }
    } else if call.require_approval.contains(&call.tool) {
        if !call.approved {
            return decision(Kind::Ask, REQUIRE_ASK_REASON);
        }
    } else if let Some(policy) = &call.policy {
        if (policy.ask_tools.contains(&call.tool) || policy.ask_tiers.contains(&tool.tier))
            && !call.approved
        {
            return decision(Kind::Ask, POLICY_ASK_REASON);
        }
    }
    decision(Kind::Allow, ALLOW_REASON)
}

#[cfg(test)]
mod unit {
    use super::*;

    fn reg() -> Registry {
        let mut r = Registry::new();
        r.register("fs.read", 0, true).unwrap();
        r.register("fs.delete", 3, true).unwrap();
        r
    }

    fn call(tool: &str) -> Call {
        Call {
            tool: tool.to_string(),
            grant: Grant::new([tool]),
            policy: None,
            kill_switch: false,
            dry_run: false,
            approved: false,
            require_approval: BTreeSet::new(),
        }
    }

    #[test]
    fn registry_rejects_second_registration_and_bad_tier() {
        let mut r = reg();
        assert_eq!(r.register("fs.read", 1, true), Err(RegistryError::AlreadyRegistered("fs.read".into())));
        assert_eq!(r.get("fs.read").unwrap().tier, 0);
        assert_eq!(r.register("x", 4, true), Err(RegistryError::TierOutOfRange(4)));
    }

    #[test]
    fn unknown_tool_denied_even_when_granted() {
        let c = call("nope");
        assert_eq!(decide(&reg(), &c).reason, UNKNOWN_REASON);
    }

    #[test]
    fn approval_does_not_widen_grant() {
        let mut c = call("fs.delete");
        c.grant = Grant::new(["fs.read"]);
        c.approved = true;
        assert_eq!(decide(&reg(), &c).kind, Kind::Deny);
    }

    #[test]
    fn tier3_asks_without_approval() {
        assert_eq!(decide(&reg(), &call("fs.delete")).kind, Kind::Ask);
    }
}
