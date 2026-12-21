# Quarantine

Skills moved here are not installable and not indexed. Each folder's `SKILL.md`
was renamed to `SKILL.md.quarantined` so no loader picks it up. Nothing was
deleted. To restore one, move it back and rename the file to `SKILL.md`, after
the reason below is answered.

| Path | Reason |
|---|---|
| agent-reach/ | Copies one site's cookies from the user's Chrome into a dedicated profile, and runs shell commands (breaker C-series, owner's call pending). |
| last30days/ | Reads browser profiles and credential helpers; scripts run shell commands and call the network. |
| taste/ | Stop hook runs a project-local `gate.mjs` when `CLAUDE_SKILL_DIR` is unset (D1); reads Chrome profile; decodes and runs code. |
| openmontage/ | AGPL-licensed pack. Licence must be cleared before use in the family app. |
| gstack/setup-browser-cookies/ | Imports cookies from the user's browser. |
| gstack/browse/ | Browser automation with profile access and a terminal agent; scripts write to other skill and Claude paths. Needed by gstack qa, canary and similar skills, which are not moved; they will fail until browse is restored or replaced. |
| gstack/gstack-upgrade/ | Migration scripts write to Claude settings and skill folders. |
| gstack/make-pdf/ | Script writes outside its folder and reads the home folder. |
| ecc/continuous-learning-v2/ | Learning hook: observer used a cloud model (now off), scrubber gaps, writes to other paths. Restore only after the gate and scrubber fixes are reviewed. |
| ecc/agent-payment-x402/, ecc/roundhouse-x402/ | Payment skills: can spend money. Need a Mahiki approval design first. |
| ecc/finance-billing-ops/, ecc/customer-billing-ops/ | Billing actions on customer accounts. Need the same approval design as payments. |
| ecc/delivery-gate/ | Hook script writes to Claude settings paths. |
| ecc/rules-distill/ | Script writes to other skill folders. |
| ecc/skill-stocktake/ | Script writes to other skill folders. |
| bmad/bmad/ | Script writes to Claude paths (knowledge.py). |
| claude-mem/2026/ | Cloud script writes to Claude paths. |
| claude-mem/mode-creator/ | Configures a Telegram bot and writes to Claude paths. |
| claude-mem/owner-goals/ | Writes goals into Claude paths. |
| claude-mem/request-progress/ | Writes request groups into Claude paths. |
| uiux/brand/ | Script writes to other skill folders (sync to token files). |
| uiux/design-system/ | Validator script writes to Claude paths. |

Open for the owner: the quarantine is by folder and was based on which scripts
write to Claude paths. Some matches are test files only (for example archify,
hyperframes, agent-cost-report), so those stayed in place. Review them next.
| hyperframes/ | Every CLI call runs an unpinned npm package (`npx --yes hyperframes@>=0.10.33`) and sends a usage beacon; the CLI is not vendored. Restore only with an exact pinned version vendored in the repo. |
| understand/ | Publish step contacts a third-party cloud host before any consent, and reads ~/.understand-anything credentials. Restore only behind an explicit Mahiki approval. |
