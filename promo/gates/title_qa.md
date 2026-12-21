# QA gates

- PASS G1: every shape sits inside the frame (4 elements checked)
- PASS G2: foreground elements do not overlap (none)
- PASS G3: text contrast >= 4.5:1 against background (WCAG AA) (worst 6.03:1)
- PASS G4: text height >= 7% of frame height (readable on a 5.4in phone) (all ok)
- PASS G5: fps is 24, 25, 30 or 60 (fps=30)
- PASS G6: duration matches fps x seconds (120 frames)
- PASS G7: every motion keyframe ends inside the clip and runs forward (all ok)
- PASS G8: each shot has a real lens (24/35/50/85/105 mm) and a framing (1 shot(s))
- PASS G9: every shot targets an element that exists (ok)
- PASS G10: every colour is a #hex value from the palette (11 colours)
- PASS G11: dark background (bg luminance < 0.05) (bg #0b0d14)
