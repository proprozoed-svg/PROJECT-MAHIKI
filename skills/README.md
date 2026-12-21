# Skills (vendored, not yet reviewed for install)

Copies of SKILL.md folders from the upstream repos listed below. Each folder keeps its upstream LICENSE where one exists.
Only the skill folders were copied. Plugins, hooks.json files, MCP configs and app code were left out.

| Folder | Upstream | Skills | Notes |
|---|---|---|---|
| superpowers | obra/superpowers | 15 | MIT |
| mattpocock | mattpocock/skills | 30 | MIT |
| ecc | affaan-m/everything-claude-code | 329 | MIT, very large |
| karpathy | multica-ai/andrej-karpathy-skills | 1 | CLAUDE.md-style guideline |
| ponytail | DietrichGebert/ponytail | 7 | MIT |
| addy | addyosmani/agent-skills | 26 | MIT |
| graphify | Graphify-Labs/graphify | 1 | Apache-2.0 |
| understand | KnowifyLab/Understand-Anything | 10 | MIT, has a cloud publish script |
| last30days | mvanhorn/last30days-skill | 1 | MIT, optional browser-cookie reads (consent-gated) |
| caveman | JuliusBrussee/caveman | 22 | Apache-2.0 |
| headroom | headroomlabs-ai/headroom | 1 | Apache-2.0 |
| bmad | bmad-code-org/BMAD-METHOD | 26 | MIT |
| uiux | nextlevelbuilder/ui-ux-pro-max-skill | 7 | MIT, calls external image APIs |
| taste | Leonxlnx/taste-skill | 2 | MIT, has a Stop hook in SKILL.md, 112 MB assets |
| archify | tt-a1i/archify | 2 | Apache-2.0, 29 MB |
| impeccable | pbakaus/impeccable | 1 | Apache-2.0 |
| pptmaster | hugohe3/ppt-master | 1 | MIT, 82 MB templates |
| diagram | cathrynlavery/diagram-design | 1 | MIT |
| anthropic | anthropics/skills | 19 | Anthropic's own skills, see upstream LICENSE per skill |
| hyperframes | heygen-com/hyperframes | 9 | Apache-2.0, telemetry to PostHog (opt-out) |
| humanizer | blader/humanizer | 1 | MIT |
| adhd | ayghri/i-have-adhd | 1 | MIT |
| marketing | coreyhaines31/marketingskills | 53 | MIT |
| gstack | garrytan/gstack | 65 | MIT, PreToolUse hooks in freeze/careful/guard |
| claude-mem | thedotmack/claude-mem | 34 | Apache-2.0 |
| openmontage | OpenMontageInc/OpenMontage | 49 | AGPL-3.0, check license before use |
| agent-reach | Panniantong/Agent-Reach | 1 | MIT, Python tool, reads cookies/CDP when enabled |

Not included: career-ops (app, not a skill), get-shit-done (installed by npx, no SKILL.md), Agent-Reach's pip runtime.

## Conflict resolution (name-level)
| Name | Kept | Dropped or renamed | Why |
|---|---|---|---|
| test-driven-development | superpowers | addy copy dropped | same job, superpowers has the precise trigger |
| handoff | claude-mem (121 lines, full HANDOFF.md) | mattpocock copy dropped | same job, claude-mem is fuller |
| retro | gstack weekly retro | mattpocock renamed `session-retro` | different jobs, same name |
| design-system | uiux (token architecture) | ecc renamed `design-system-audit` | different jobs (build vs audit) |
| benchmark | gstack web perf | ecc renamed `performance-baseline` | ecc also covers API latency, kept it |

Note: plugin hooks.json files are still not installed. Only SKILL.md frontmatter hooks are present (taste-skill, gstack guard skills).
Trigger-level overlap (e.g. several code-review skills across repos) is not resolved here.
