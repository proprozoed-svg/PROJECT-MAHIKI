#!/usr/bin/env python3
"""Staged scene pipeline for 3D / video output. Standard library only.

Stages. Each writes an artifact you can open and judge before the next one:
  1 boxes   a box for every element, from layout words in the spec
  2 shapes  each box replaced by the rough form of the thing
  3 color   palette + gradients applied, real text drawn
  4 plan    camera, lights, materials, timing, render settings
  5 qa      pass/fail gates; build is refused on any FAIL
  6 build   blender_build.py (run inside Blender) + ffmpeg command,
            and a 2D proxy video (boxes morph into colored shapes)

Usage:
  python3 pipeline.py examples/hero_spec.json out/hero [--palette my_palette.json]

Exit code 0 = all gates pass. Exit code 2 = a gate failed, nothing built.
"""
import argparse
import json
import math
import os
import sys

DEFAULT_PALETTE = {
    # Defaults follow the user's standing preferences: dark theme,
    # blue headings, purple definitions, red underlined key lines,
    # green examples, orange formulas. Override with --palette.
    "bg": "#0b0d14",
    "bg2": "#1c1f3a",
    "text": "#e8eaf2",
    "muted": "#8b90a8",
    "heading": "#4f8cff",
    "definition": "#b388ff",
    "key_line": "#ff5c5c",
    "example": "#4cd964",
    "formula": "#ff9f43",
    "object": "#2a2f4a",
    "object2": "#4f8cff",
}

ROLE_TO_PALETTE = {
    "heading": "heading", "definition": "definition", "key_line": "key_line",
    "example": "example", "formula": "formula", "text": "text",
}

DEFAULT_SIZE = {  # fraction of frame width, height
    "background": (1.0, 1.0), "floor": (0.6, 0.18), "phone": (0.2, 0.6),
    "text": (0.5, 0.1), "card": (0.22, 0.14),
}

EASE = {
    "linear": lambda t: t,
    "easeOutCubic": lambda t: 1 - (1 - t) ** 3,
    "easeInOutCubic": lambda t: 4 * t ** 3 if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2,
}

GATE_FAILS = []


# ---------- helpers ----------

def hex_lum(hex_color):
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(a, b):
    la, lb = sorted([hex_lum(a), hex_lum(b)], reverse=True)
    return (la + 0.05) / (lb + 0.05)


def place_rect(place, w, h):
    """Layout words -> (x, y, w, h) fractions. Words: top|bottom, left|right; default middle/center."""
    if place in (None, "", "full"):
        return (0.0, 0.0, 1.0, 1.0)
    tokens = place.split("-")
    if "top" in tokens:
        y = 0.06
    elif "bottom" in tokens:
        y = 0.94 - h
    else:
        y = 0.5 - h / 2
    if "left" in tokens:
        x = 0.06
    elif "right" in tokens:
        x = 0.94 - w
    else:
        x = 0.5 - w / 2
    return (x, y, w, h)


def shape_rect(kind, box, W, H):
    """Stage 2: fit the real form inside its box (pixels in, pixels out)."""
    x, y, w, h = box
    if kind == "phone":  # 9:19.5 phone proportion, centred in the box
        aspect = 9 / 19.5                      # aspect in PIXELS, not fractions
        if (w * W) / (h * H) > aspect:
            nw, nh = h * H * aspect / W, h
        else:
            nw, nh = w, (w * W) / aspect / H
        return (x + (w - nw) / 2, y + (h - nh) / 2, nw, nh)
    if kind == "floor":  # ellipse footprint, a bit smaller than its box
        return (x + w * 0.05, y + h * 0.2, w * 0.9, h * 0.6)
    if kind == "card":
        return (x, y, w, h)
    return (x, y, w, h)


def lerp_rect(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(4))


# ---------- stage renderers (return SVG strings) ----------

def svg_doc(W, H, body, defs=""):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
            f'<defs>{defs}</defs>{body}</svg>')


def draw_element(el, rect, W, H, pal, fill_mode, t_fill=1.0, t_text=1.0, show_box=None):
    """fill_mode: 'none' (outline only), 'grey' (stage 2), 'color' (stage 3 / frames)."""
    out = []
    x, y, w, h = rect[0] * W, rect[1] * H, rect[2] * W, rect[3] * H
    kind = el["kind"]
    if show_box is not None:  # dashed box outline with label
        bx, by, bw, bh = show_box[0] * W, show_box[1] * H, show_box[2] * W, show_box[3] * H
        out.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="none" '
                   f'stroke="#ffd166" stroke-dasharray="10 8" stroke-width="3" opacity="{1 - t_fill if fill_mode == "color" else 1}"/>')
        out.append(f'<text x="{bx + 8:.1f}" y="{by + 26:.1f}" font-size="22" fill="#ffd166" font-family="monospace">'
                   f'{el["id"]} [{el.get("place", "")}]</text>')
    if fill_mode == "none":
        return "".join(out)

    if kind == "text":
        role = el.get("role", "text")
        color = pal[ROLE_TO_PALETTE.get(role, "text")]
        if fill_mode == "grey":
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="12" fill="#7a7f96"/>')
        else:
            size = h * 0.62
            label = html_escape(el.get("text", el["id"]))
            deco = ""
            if role == "key_line":
                deco = f' text-decoration="underline" '
            out.append(f'<text x="{x + w / 2:.1f}" y="{y + h * 0.72:.1f}" text-anchor="middle" font-size="{size:.1f}" '
                       f'font-weight="700" font-family="system-ui, sans-serif" fill="{color}" opacity="{t_text:.2f}"{deco}>{label}</text>')
        return "".join(out)

    if kind == "floor":
        fill = "#7a7f96" if fill_mode == "grey" else "url(#gObj)"
        out.append(f'<ellipse cx="{x + w / 2:.1f}" cy="{y + h / 2:.1f}" rx="{w / 2:.1f}" ry="{h / 2:.1f}" '
                   f'fill="{fill}" opacity="{t_fill:.2f}"/>')
        return "".join(out)

    if kind == "phone":
        fill = "#7a7f96" if fill_mode == "grey" else "url(#gObj)"
        r = min(w, h) * 0.12
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{r:.1f}" fill="{fill}" opacity="{t_fill:.2f}"/>')
        if fill_mode == "color":
            pad = w * 0.07
            out.append(f'<rect x="{x + pad:.1f}" y="{y + h * 0.08:.1f}" width="{w - 2 * pad:.1f}" height="{h * 0.84:.1f}" '
                       f'rx="{r * 0.6:.1f}" fill="url(#gScreen)" opacity="{t_fill:.2f}"/>')
        return "".join(out)

    # background, card and anything else: rounded rect
    if kind == "background":
        if fill_mode == "grey":  # stage 2 keeps the plain canvas; no grey wash over the shapes
            return ""
        return f'<rect x="0" y="0" width="{W}" height="{H}" fill="url(#gBg)" opacity="{t_fill:.2f}"/>'
    fill = "#7a7f96" if fill_mode == "grey" else "url(#gObj)"
    out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{min(w, h) * 0.15:.1f}" '
               f'fill="{fill}" opacity="{t_fill:.2f}"/>')
    if el.get("text") and fill_mode == "color":  # e.g. a notification card's line
        color = pal[ROLE_TO_PALETTE.get(el.get("role", "text"), "text")]
        out.append(f'<text x="{x + w / 2:.1f}" y="{y + h * 0.6:.1f}" text-anchor="middle" font-size="{h * 0.28:.1f}" '
                   f'font-weight="600" font-family="system-ui, sans-serif" fill="{color}" opacity="{t_text:.2f}">'
                   f'{html_escape(el["text"])}</text>')
    return "".join(out)


def html_escape(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def defs_for(pal):
    return (
        f'<linearGradient id="gBg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{pal["bg"]}"/>'
        f'<stop offset="1" stop-color="{pal["bg2"]}"/></linearGradient>'
        f'<linearGradient id="gObj" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{pal["object"]}"/>'
        f'<stop offset="1" stop-color="{pal["object2"]}"/></linearGradient>'
        f'<linearGradient id="gScreen" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{pal["bg2"]}"/>'
        f'<stop offset="1" stop-color="{pal["heading"]}"/></linearGradient>'
    )


def stage_svg(spec, pal, stage):
    W, H = spec["size"]
    els = spec["elements"]
    body = []
    if stage == 1:
        for e in els:
            body.append(draw_element(e, e["box"], W, H, pal, "none", show_box=e["box"]))
        return svg_doc(W, H, f'<rect width="{W}" height="{H}" fill="#0b0d14"/>' + "".join(body))
    if stage == 2:
        for e in els:
            body.append(draw_element(e, e["shape"], W, H, pal, "grey"))
        return svg_doc(W, H, f'<rect width="{W}" height="{H}" fill="#14161f"/>' + "".join(body))
    for e in els:
        body.append(draw_element(e, e["shape"], W, H, pal, "color"))
    return svg_doc(W, H, "".join(body), defs_for(pal))


def frame_svg(spec, pal, t_morph, t_color):
    """One frame of the proxy video: box outlines melt into colored shapes."""
    W, H = spec["size"]
    body = []
    for e in spec["elements"]:
        if e["kind"] == "background":
            body.append(draw_element(e, e["shape"], W, H, pal, "color", t_fill=t_color))
            continue
        rect = lerp_rect(e["box"], e["shape"], t_morph)
        body.append(draw_element(e, rect, W, H, pal, "color", t_fill=t_color, t_text=t_color,
                                 show_box=e["box"] if t_morph < 1 else None))
    return svg_doc(W, H, "".join(body), defs_for(pal))


# ---------- stage data ----------

def stage_boxes(spec):
    W, H = spec["size"]
    for e in spec["elements"]:
        if "rect" in e:  # explicit [x, y, w, h] fractions wins over layout words
            e["box"] = list(e["rect"])
            continue
        w, h = e.get("size", DEFAULT_SIZE.get(e["kind"], (0.2, 0.2)))
        e["box"] = list(place_rect(e.get("place", "full"), w, h))
    return spec


def stage_shapes(spec):
    W, H = spec["size"]
    for e in spec["elements"]:
        e["shape"] = list(shape_rect(e["kind"], e["box"], W, H))
    return spec


def stage_plan(spec, pal):
    fps = spec.get("fps", 30)
    dur = spec.get("duration_s", 4)
    els = spec["elements"]
    subj = next((e for e in els if e["kind"] == "phone"), els[0])
    shots = spec.get("shots") or [{"name": "main", "start_s": 0, "end_s": dur, "framing": "medium",
                                    "lens_mm": 50, "camera_target": subj["id"]}]
    cx = subj["shape"][0] + subj["shape"][2] / 2
    cy = subj["shape"][1] + subj["shape"][3] / 2
    # rule of thirds: put the subject on the third line nearest its centre
    tx = 1 / 3 if cx < 0.5 else 2 / 3
    ty = 1 / 3 if cy < 0.5 else 2 / 3
    dist = {"close": 1.2, "medium": 2.5, "wide": 4.0}
    for s in shots:
        s.setdefault("lens_mm", 50)
        s.setdefault("framing", "medium")
        s.setdefault("camera_target", subj["id"])
        s["camera"] = {
            "lens_mm": s["lens_mm"], "sensor_mm": 36,
            "distance_m": dist.get(s["framing"], 2.5), "height_m": 1.4,
            "subject_on_thirds_xy": [round(tx, 3), round(ty, 3)],
        }
    key_color = "#ffffff"
    lights = {
        "key": {"azimuth_deg": 45, "elevation_deg": 35, "power_w": 800, "kelvin": 5600},
        "fill": {"azimuth_deg": -45, "elevation_deg": 15, "power_w": 320, "kelvin": 6500},
        "rim": {"azimuth_deg": 150, "elevation_deg": 25, "power_w": 500, "color": pal["definition"]},
    }
    materials = {}
    for e in els:
        k = e["kind"]
        if k == "phone":
            materials[e["id"]] = {"base_color": pal["object"], "roughness": 0.2, "metallic": 0.6,
                                  "coat": 0.5, "screen_emission": pal["heading"], "screen_strength": 2.0}
        elif k == "floor":
            materials[e["id"]] = {"base_color": pal["bg2"], "roughness": 0.8, "metallic": 0.0}
        elif k == "text":
            materials[e["id"]] = {"emission_color": pal[ROLE_TO_PALETTE.get(e.get("role", "text"), "text")],
                                  "emission_strength": 1.5, "extrude_m": 0.02}
        elif k == "background":
            materials[e["id"]] = {"world_top": pal["bg2"], "world_bottom": pal["bg"]}
        else:
            materials[e["id"]] = {"base_color": pal["object"], "roughness": 0.4, "metallic": 0.0}
    motion = []
    for e in els:
        if e["kind"] == "phone":
            motion.append({"id": e["id"], "prop": "rotation_z_deg", "from": 0, "to": 360,
                           "start_s": 0, "end_s": dur, "ease": "linear"})
        if e["kind"] == "card":
            motion.append({"id": e["id"], "prop": "slide_in_x", "from": 1.2, "to": 0,
                           "start_s": 1.0, "end_s": 1.6, "ease": "easeOutCubic"})
        if e["kind"] == "text":
            motion.append({"id": e["id"], "prop": "opacity", "from": 0, "to": 1,
                           "start_s": 0.2, "end_s": 0.8, "ease": "easeInOutCubic"})
    frames = int(round(dur * fps))
    out_mp4 = "hero.mp4"
    return {
        "fps": fps, "duration_s": dur, "frames": frames,
        "shots": shots, "lights": lights, "key_color_note": key_color,
        "materials": materials, "motion": motion,
        "render": {
            "engine": "CYCLES", "samples": 128, "denoise": True,
            "resolution": spec["size"], "output": "PNG sequence",
            "preview_engine": "BLENDER_EEVEE", "preview_samples": 32,
        },
        "encode": {
            "command": f"ffmpeg -framerate {fps} -i frames/%04d.png -c:v libx264 -crf 18 "
                       f"-preset slow -pix_fmt yuv420p -movflags +faststart {out_mp4}",
            "output": out_mp4,
        },
    }


# ---------- QA gates ----------

def gate(gid, rule, ok, detail):
    return {"id": gid, "rule": rule, "pass": bool(ok), "detail": detail}


def run_qa(spec, pal, plan):
    W, H = spec["size"]
    g = []
    els = spec["elements"]
    eps = 1e-6
    inframe = all(-eps <= e["shape"][0] and -eps <= e["shape"][1] and
                  e["shape"][0] + e["shape"][2] <= 1 + eps and e["shape"][1] + e["shape"][3] <= 1 + eps
                  for e in els)
    g.append(gate("G1", "every shape sits inside the frame", inframe, f"{len(els)} elements checked"))

    fg = [e for e in els if e["kind"] not in ("background", "floor")]
    overlaps = []
    for i in range(len(fg)):
        for j in range(i + 1, len(fg)):
            a, b = fg[i]["shape"], fg[j]["shape"]
            ox = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
            oy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
            if ox > 0.005 and oy > 0.005:
                overlaps.append(f"{fg[i]['id']}x{fg[j]['id']}")
    g.append(gate("G2", "foreground elements do not overlap", not overlaps,
                  "none" if not overlaps else ", ".join(overlaps)))

    texts = [e for e in els if e["kind"] == "text"]
    worst = None
    for e in texts:
        c = contrast(pal[ROLE_TO_PALETTE.get(e.get("role", "text"), "text")], pal["bg"])
        worst = c if worst is None else min(worst, c)
    g.append(gate("G3", "text contrast >= 4.5:1 against background (WCAG AA)",
                  worst is None or worst >= 4.5,
                  "no text" if worst is None else f"worst {worst:.2f}:1"))

    small = [e["id"] for e in texts if e["shape"][3] * H < 0.07 * H]
    g.append(gate("G4", "text height >= 7% of frame height (readable on a 5.4in phone)",
                  not small, "all ok" if not small else ", ".join(small)))

    g.append(gate("G5", "fps is 24, 25, 30 or 60", plan["fps"] in (24, 25, 30, 60), f"fps={plan['fps']}"))
    g.append(gate("G6", "duration matches fps x seconds",
                  plan["frames"] == round(plan["duration_s"] * plan["fps"]), f"{plan['frames']} frames"))

    bad_motion = [m["id"] for m in plan["motion"] if m["end_s"] > plan["duration_s"] or m["end_s"] <= m["start_s"]]
    g.append(gate("G7", "every motion keyframe ends inside the clip and runs forward",
                  not bad_motion, "all ok" if not bad_motion else ", ".join(bad_motion)))

    lens_ok = all(s["camera"]["lens_mm"] in (24, 35, 50, 85, 105) for s in plan["shots"])
    g.append(gate("G8", "each shot has a real lens (24/35/50/85/105 mm) and a framing",
                  lens_ok, f"{len(plan['shots'])} shot(s)"))

    cover = {s["camera_target"] for s in plan["shots"]}
    ids = {e["id"] for e in els}
    g.append(gate("G9", "every shot targets an element that exists",
                  cover <= ids, "ok" if cover <= ids else f"missing {cover - ids}"))

    palette_ok = all(v.startswith("#") and len(v) in (4, 7) for v in pal.values())
    g.append(gate("G10", "every colour is a #hex value from the palette", palette_ok, f"{len(pal)} colours"))

    g.append(gate("G11", "dark background (bg luminance < 0.05)", hex_lum(pal["bg"]) < 0.05,
                  f"bg {pal['bg']}"))
    return g


# ---------- build ----------

BLENDER_TEMPLATE = '''#!/usr/bin/env python3
"""Run INSIDE Blender:  blender -b -P blender_build.py -- plan.json out_frames/
NOT RUN in this environment (Blender is not installed here). Written from plan.json.
"""
import sys, json, math
import bpy

argv = sys.argv[sys.argv.index("--") + 1:]
plan = json.load(open(argv[0]))
out_dir = argv[1]

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.resolution_x, scene.render.resolution_y = plan["render"]["resolution"]
scene.render.fps = plan["fps"]
scene.frame_start, scene.frame_end = 1, plan["frames"]
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = out_dir.rstrip("/") + "/"
scene.render.engine = "CYCLES"
scene.cycles.samples = plan["render"]["samples"]
scene.cycles.use_denoising = plan["render"]["denoise"]

def mat(name, base=(0.1, 0.1, 0.1, 1), rough=0.5, metal=0.0, emit=None, emit_strength=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = base
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    if emit:
        b.inputs["Emission Color"].default_value = emit
        b.inputs["Emission Strength"].default_value = emit_strength
    return m

def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (1.0,)

spec = json.load(open(argv[0].replace("plan.json", "spec_shapes.json")))
W, H = plan["render"]["resolution"]
for el in spec["elements"]:
    x, y, w, h = el["shape"]
    mdef = plan["materials"][el["id"]]
    kind = el["kind"]
    if kind == "text":
        bpy.ops.object.text_add(location=(x * 4, 0, 1 - y * 2))
        obj = bpy.context.object
        obj.data.body = el.get("text", el["id"])
        obj.data.extrude = mdef.get("extrude_m", 0.02)
        obj.data.size = 0.2
        obj.data.materials.append(mat(el["id"], emit=hex_rgb(mdef["emission_color"]),
                                      emit_strength=mdef["emission_strength"]))
    elif kind == "background":
        continue  # world colour gradient set below
    else:
        bpy.ops.mesh.primitive_cube_add(size=1, location=(x * 4 + w * 2, 0, 1 - (y + h / 2) * 2))
        obj = bpy.context.object
        obj.scale = (w * 2, 0.02, h)
        obj.data.materials.append(mat(el["id"], base=hex_rgb(mdef.get("base_color", "#2a2f4a")),
                                      rough=mdef.get("roughness", 0.4), metal=mdef.get("metallic", 0.0)))
    if kind == "phone":
        screen = mat(el["id"] + "_screen", base=hex_rgb(mdef["screen_emission"]), rough=0.1,
                     emit=hex_rgb(mdef["screen_emission"]), emit_strength=mdef["screen_strength"])
        obj.data.materials.append(screen)
    for m in plan["motion"]:
        if m["id"] != el["id"] or m["prop"] != "rotation_z_deg":
            continue
        obj.rotation_euler = (0, 0, 0)
        obj.rotation_euler.z = math.radians(m["from"])
        obj.keyframe_insert("rotation_euler", index=2, frame=1)
        obj.rotation_euler.z = math.radians(m["to"])
        obj.keyframe_insert("rotation_euler", index=2, frame=plan["frames"])

# world gradient (top/bottom) and lights from the plan
world = bpy.data.worlds.new("bg")
scene.world = world
world.use_nodes = True
bg_node = world.node_tree.nodes["Background"]
bg_node.inputs["Color"].default_value = hex_rgb(plan["materials"][spec["elements"][0]["id"]].get("world_bottom", "#0b0d14"))
bg_node.inputs["Strength"].default_value = 0.6

for name, L in plan["lights"].items():
    ld = bpy.data.lights.new(name, type="AREA")
    ld.energy = L["power_w"]
    ld.color = (1, 1, 1) if "kelvin" in L else hex_rgb(L["color"])[:3]
    lo = bpy.data.objects.new(name, ld)
    bpy.context.collection.objects.link(lo)
    lo.location = (4 * math.cos(math.radians(L["azimuth_deg"])), 4 * math.sin(math.radians(L["azimuth_deg"])), 2)
    lo.rotation_euler = (math.radians(90 - L["elevation_deg"]), 0, math.radians(L["azimuth_deg"]))

cam_data = bpy.data.cameras.new("cam")
cam_data.lens = plan["shots"][0]["camera"]["lens_mm"]
cam_data.sensor_width = plan["shots"][0]["camera"]["sensor_mm"]
cam = bpy.data.objects.new("cam", cam_data)
bpy.context.collection.objects.link(cam)
cam.location = (0, -plan["shots"][0]["camera"]["distance_m"], plan["shots"][0]["camera"]["height_m"])
cam.rotation_euler = (math.radians(85), 0, 0)
scene.camera = cam

bpy.ops.render.render(animation=True)
'''


def write_build(out, spec, plan):
    """Write the Blender script and spec_shapes.json next to plan.json."""
    with open(os.path.join(out, "blender_build.py"), "w") as f:
        f.write(BLENDER_TEMPLATE)
    with open(os.path.join(out, "spec_shapes.json"), "w") as f:
        json.dump(spec, f, indent=2)


def run():
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("out")
    ap.add_argument("--palette", help="JSON file that overrides DEFAULT_PALETTE keys")
    ap.add_argument("--no-frames", action="store_true", help="skip the proxy video frames")
    a = ap.parse_args()

    pal = dict(DEFAULT_PALETTE)
    if a.palette:
        pal.update(json.load(open(a.palette, encoding="utf-8")))
    spec = json.load(open(a.spec, encoding="utf-8"))
    os.makedirs(a.out, exist_ok=True)

    def save(name, text):
        with open(os.path.join(a.out, name), "w", encoding="utf-8") as f:
            f.write(text)

    # Stage 1: boxes
    spec = stage_boxes(spec)
    save("01_boxes.svg", stage_svg(spec, pal, 1))
    save("01_boxes.json", json.dumps([{"id": e["id"], "box": e["box"]} for e in spec["elements"]], indent=2))

    # Stage 2: shapes
    spec = stage_shapes(spec)
    save("02_shapes.svg", stage_svg(spec, pal, 2))
    save("02_shapes.json", json.dumps([{"id": e["id"], "shape": e["shape"]} for e in spec["elements"]], indent=2))

    # Stage 3: colour + gradients + text
    save("03_color.svg", stage_svg(spec, pal, 3))
    save("palette_used.json", json.dumps(pal, indent=2))

    # Stage 4: plan
    plan = stage_plan(spec, pal)
    save("04_plan.json", json.dumps(plan, indent=2))

    # Stage 5: QA gates
    gates = run_qa(spec, pal, plan)
    failed = [x for x in gates if not x["pass"]]
    save("05_qa.json", json.dumps(gates, indent=2))
    save("05_qa.md", "# QA gates\n\n" + "\n".join(
        f"- {'PASS' if x['pass'] else 'FAIL'} {x['id']}: {x['rule']} ({x['detail']})" for x in gates) + "\n")
    for x in gates:
        print(f"{'PASS' if x['pass'] else 'FAIL'} {x['id']} {x['rule']} [{x['detail']}]")
    if failed:
        print(f"\n{len(failed)} gate(s) failed. Nothing built. Fix the spec and re-run.")
        sys.exit(2)

    # Stage 6: build
    write_build(a.out, spec, plan)
    save("frames_plan.json", json.dumps({"frame_svg_dir": "frames_svg", "count": int(spec.get("duration_s", 4) * plan["fps"])}))
    if not a.no_frames:
        fdir = os.path.join(a.out, "frames_svg")
        os.makedirs(fdir, exist_ok=True)
        total = int(round(spec.get("duration_s", 4) * plan["fps"]))
        morph = int(total * 0.5)  # first half: boxes melt into shapes
        for i in range(total):
            t = EASE["easeInOutCubic"](min(1.0, i / max(1, morph - 1)))
            svg = frame_svg(spec, pal, t, t)
            with open(os.path.join(fdir, f"{i + 1:04d}.svg"), "w") as f:
                f.write(svg)
    print(f"\nAll {len(gates)} gates pass. Built {a.out}/ (Blender script + ffmpeg command in 04_plan.json).")


def main():
    try:
        return run()
    except (OSError, ValueError, KeyError, TypeError) as exc:  # a bad spec: one clear line, not a traceback
        what = f"missing field {exc}" if isinstance(exc, KeyError) else str(exc)
        print(f"error: could not use the spec: {what}. Compare it with examples/hero_spec.json.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
