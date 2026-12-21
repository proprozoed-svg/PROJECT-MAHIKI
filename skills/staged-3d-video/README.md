# staged-3d-video

A portable Agent Skill that makes 3D and video output in stages, so results are not one-shot generic.

Stages: boxes, shapes, colour and gradients, reference and framing, lighting, materials, motion, render settings, QA gates, build.

- `SKILL.md`: the procedure the agent follows.
- `scripts/pipeline.py`: stdlib-only Python. Runs stages 1 to 6 and the QA gates. No pip installs.
- `scripts/rasterize.js`: SVG to PNG through Playwright Chromium. Optional.
- `examples/hero_spec.json`: example spec.
- `out/hero/`: output from running the example. Stills, plan, QA report, Blender script, proxy video.

## Install

Claude Code (personal):
```bash
mkdir -p ~/.claude/skills && cp -r staged-3d-video ~/.claude/skills/
```
Claude Code (project):
```bash
mkdir -p .claude/skills && cp -r staged-3d-video .claude/skills/
```
Codex and other agents that read `SKILL.md` folders: copy the folder into that tool's skills directory, or point the agent at `SKILL.md` and `scripts/` directly.

## Quick test
```bash
python3 scripts/pipeline.py examples/hero_spec.json out/hero
node scripts/rasterize.js out/hero/02_shapes.svg out/hero/stills   # needs playwright
```

## Requirements
- Python 3.9+ (stdlib only) for the pipeline.
- Node + Playwright + Chromium, optional, for PNG stills and proxy frames.
- ffmpeg, to encode video.
- Blender 3.6+ (optional), to run `blender_build.py` for real 3D renders.

## Not built
See the NOT_BUILT section in `SKILL.md`. The short version: no real 3D render was run here, the Blender script is syntax-checked only, and the QA gates check rules, not taste.

## License
MIT. See `LICENSE`.
