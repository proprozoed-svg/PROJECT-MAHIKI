---
name: staged-3d-video
description: Makes 3D or video output in stages (boxes, then shapes, then palette and gradients, then camera, light, materials, motion, render, QA gates) instead of one shot, so results are not generic. Use for any 3D scene, product shot, explainer clip or animated video.
---

# Staged 3D / video

One-shot prompts give generic output. This skill forces a pipeline. Each stage writes an artifact you can look at. Do not move on until the stage gate passes.

## When to use
- Any 3D scene, product shot, explainer, title card, or short animated clip.
- Skip it for a single still image with no motion or camera.

## The stages

| # | Stage | You decide | Artifact | Gate |
|---|---|---|---|---|
| 1 | **Boxes** (layout) | Where each element sits: `place` words or an explicit `rect` | `01_boxes.svg` | every element has a box, nothing off-frame |
| 2 | **Shapes** (form) | Replace each box with the real form: phone = 9:19.5 slab, floor = ellipse, text = its line | `02_shapes.svg` | shapes match the thing's proportions |
| 3 | **Colour and gradients** | Palette from the user's prefs (or per-project palette); gradients; real text | `03_color.svg` | text contrast >= 4.5:1, dark bg if dark theme |
| 4 | **Reference and framing** | Reference images to copy (silhouette, proportions, mood); shot list: framing, lens, subject on a third | `04_plan.json` `shots` | lens in 24/35/50/85/105 mm, target exists |
| 5 | **Lighting** | 3-point: key 45 deg, fill opposite and weaker, rim tinted with the palette | `04_plan.json` `lights` | three lights, rim colour from palette |
| 6 | **Materials and textures** | Base colour, roughness, metallic, emission per element | `04_plan.json` `materials` | every element has a material |
| 7 | **Motion and timing** | Keyframes with start/end seconds and easing (linear, easeOutCubic, easeInOutCubic) | `04_plan.json` `motion` | keyframes inside the clip, run forward |
| 8 | **Render settings** | Engine, samples, denoise, resolution, fps (24/25/30/60) | `04_plan.json` `render` | fps valid, frames = fps x seconds |
| 9 | **QA** | Run every gate below | `05_qa.md` | ALL PASS, or fix the spec and re-run |
| 10 | **Build** | Blender script + ffmpeg encode + 2D proxy video | `blender_build.py`, `hero_proxy.mp4` | only after QA passes |

## Run it
```bash
python3 scripts/pipeline.py SPEC.json OUT_DIR [--palette palette.json] [--no-frames] [--fps 60|120]
```
- Frame rate: spec `fps` (default 60). `--fps 120` builds a 120 fps version. Timing is in seconds, so the same clip plays at the right speed at either rate. Devices with a 120 Hz screen can use the 120 build.
- Spec format: see `examples/hero_spec.json`.
- Exit 0 = all gates pass. Exit 2 = something failed; nothing is built.
- Stage 3 colours come from `DEFAULT_PALETTE` in `scripts/pipeline.py`. It matches the user's standing prefs: dark bg, blue headings, purple definitions, red underlined key lines, green examples, orange formulas. Pass `--palette` for a project palette.
- To look at the stages: `node scripts/rasterize.js OUT_DIR/02_shapes.svg OUT_DIR/stills` (uses the local Chromium via Playwright).

## Gates (the rubric)
- G1 every shape is inside the frame
- G2 foreground elements do not overlap (background and floor may)
- G3 text contrast >= 4.5:1 on the background (WCAG AA)
- G4 text is >= 7% of frame height (readable on a 5.4 in phone)
- G5 fps is 24, 25, 30 or 60
- G6 frame count = fps x duration
- G7 every motion keyframe ends inside the clip and runs forward
- G8 each shot has a real lens and framing
- G9 every shot targets an element that exists
- G10 every colour is a hex value from the palette
- G11 dark background when the theme is dark

A stage is done when its artifact has been looked at, not just written. If a gate fails, fix the spec and re-run the whole pipeline.

## Real 3D: Blender (bpy)
- Stage 10 writes `blender_build.py`: `scripts/blender_template.py` with this run's plan and layout embedded, so the script is self-contained.
- Run headless (Blender 3.6+, tested on 5.3.1):
  `blender -b -P blender_build.py -- --out frames/ [--frames N] [--scale PCT] [--samples N]`
  or with the pip module: `python3 blender_build.py -- --out frames/` (`pip install bpy`, Python 3.13 wheel tested).
- What it builds: stage 1 boxes become empties at the layout position, stage 2 shapes become boxes, the phone with a screen face, a floor ellipse, extruded text, a card with a label. Stage 3 colours become Principled materials (sRGB hex converted to linear, view transform "Standard" so hex values stay faithful). Lights are the 3-point rig from the plan (rim colour from the palette). A top-to-bottom world gradient is the background. Camera distance comes from the lens and frame width, with a track-to tilt. Keyframes come from the motion list in seconds.
- Motion: rotation (turntable), slide-in on the card, and fade-in on text (Cycles has no opacity, so it fades emission).
- Frames: `frames/f_0001.png` ... Encode with the command in `04_plan.json` (`ffmpeg -framerate <fps> ...`).
- Timing: 60 fps is the default. A 120 fps build doubles the frame count, so render time doubles.
- ffmpeg is needed for the encode step.
- Reference gathering needs you (or the user) to supply images. The skill does not fetch them.

## Proxy video (runs anywhere)
The pipeline draws a 2D proxy: the stage-1 boxes melt into the stage-3 colored shapes over half the clip, then hold. It shows the pipeline works end to end. It is **not** a 3D render. Do not call it one.

## NOT_BUILT (say so plainly)
- Full-quality render (1920x1080, 128 samples) is slow on CPU. Test renders use half size and fewer samples. GPU rendering is not set up.
- Thirds shift is off by default (layout from stage 1 wins). Set `apply_thirds` in the plan to use it.
- Bezier easing is Blender's default curve, not the exact easeInOutCubic maths.
- Key red underlined lines are not drawn in 3D yet.
- No texture images, HDRIs or photo references are generated. Gather them yourself.
- No audio, voice-over or music.
- No automatic check of whether the image looks good to a human. The gates check rules, not taste. Look at the stills.
- The one-shot vs staged comparison is not benchmarked. The staged artifacts are shown in the example, not a measured score.
