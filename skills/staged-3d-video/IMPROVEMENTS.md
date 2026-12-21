# Improvements: staged-3d-video

Ranked by value and risk. Researched 2026-12-21 (web search; Agent-Reach not installed).

## Verified this pass
- `pipeline.py examples/hero_spec.json` passes all 11 gates (G1-G11) on the branch, exit 0.

## Next, ranked
1. **Gates check rules, not taste.** The skill already says so. Add a still-image check (contrast of the rendered PNG, not just the SVG hex) so the QA gate reads real pixels. Medium effort. Not done.
2. **Blender path is unrun.** `blender_build.py` is syntax-checked only. Needs Blender 3.6+ in CI or a user run. Owner or CI step. Not done.
3. **Skill trigger accuracy.** The description should be tested with should-trigger and should-not-trigger prompts (agentskills.io, optimizing descriptions: https://agentskills.io/skill-creation/optimizing-descriptions). Not done.
4. **Stage 4 reference images are user-supplied.** Document a default reference folder so the skill does not stall waiting for images. Docs only, low risk. Not done.

Nothing was changed in code in this pass.
