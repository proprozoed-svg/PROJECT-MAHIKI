# hero_blender: real Blender render proof (60 fps)

- Built by: `python3 scripts/pipeline.py examples/hero_spec.json OUT` (60 fps default), then
  `blender -b -P blender_build.py -- --out frames/ --scale 50 --samples 16` (the proof is half size, 16 samples).
- Proof: `proof/hero_60fps_half.mp4` (960x540, 60 fps, 240 frames, 4 s). Stills at frames 1, 60, 150.
- Full quality: `--scale 100` (1920x1080) with the plan's 128 samples. Expect much longer render time on CPU.
- Ran on: Blender/bpy 5.3.1 (pip wheel), CPU only (4 cores), Cycles, no GPU.
