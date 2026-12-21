#!/usr/bin/env python3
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
