"""RipperCLI headless Blender bridge.

Runs *inside a container* via:
    blender --background --python headless_bridge.py

Same whitelist-only design as the GUI addon (rippercli_mcp_addon.py) - a
fixed COMMANDS dict, no exec/eval, no arbitrary code path - but adapted for
--background mode:

- Single-threaded blocking accept loop instead of a thread+queue+timer dance,
  since there's no GUI event loop here to drive bpy.app.timers.
- No get_viewport_screenshot (there is no viewport in --background mode).
  Replaced with get_scene_preview, a fast low-res render.
- Scene state persists in /data/scene.blend across container restarts if
  present; save_scene writes it there.

Binds 0.0.0.0 *inside the container only*. Publish the container port to the
host as 127.0.0.1:9876:9876 (never 0.0.0.0:9876:9876) so it stays invisible
to anything outside your machine, same as the GUI addon's socket.
"""

import bpy
import datetime
import json
import os
import socket

HOST = "0.0.0.0"
PORT = 9876
DATA_DIR = "/data"
SCENE_PATH = os.path.join(DATA_DIR, "scene.blend")
OUTPUT_DIR = os.path.join(DATA_DIR, "outputs")
AUDIT_LOG_PATH = os.path.join(DATA_DIR, "audit.log")

# Commands that mutate/destroy something irreversible from the user's chair.
# The bridge itself refuses these unless the request carries confirm=True -
# server.py never sets that without the model asking the user in chat first.
CONFIRM_REQUIRED = {"delete_object", "save_scene"}


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _safe_output_path(filename):
    filename = os.path.basename(str(filename)) or "output.png"
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    return os.path.join(OUTPUT_DIR, filename)


def _log_audit(cmd_type, params, outcome):
    """Append every command attempt - allowed, blocked, or errored - to a
    plain-text log so nothing runs invisibly. Never raises."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        line = f"{datetime.datetime.now().isoformat()} | {cmd_type} | {outcome} | {json.dumps(params, default=str)}\n"
        with open(AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def _vec3(params, key, default):
    val = params.get(key, default)
    if val is None:
        return None
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        raise ValueError(f"{key!r} must be a 3-element [x, y, z] list")
    return tuple(float(v) for v in val)


PRIMITIVE_ADDERS = {
    "cube": lambda **kw: bpy.ops.mesh.primitive_cube_add(**kw),
    "sphere": lambda **kw: bpy.ops.mesh.primitive_uv_sphere_add(**kw),
    "cylinder": lambda **kw: bpy.ops.mesh.primitive_cylinder_add(**kw),
    "cone": lambda **kw: bpy.ops.mesh.primitive_cone_add(**kw),
    "plane": lambda **kw: bpy.ops.mesh.primitive_plane_add(**kw),
    "torus": lambda **kw: bpy.ops.mesh.primitive_torus_add(**kw),
    "monkey": lambda **kw: bpy.ops.mesh.primitive_monkey_add(**kw),
}


def h_get_scene_info(params):
    objs = [{"name": o.name, "type": o.type, "location": list(o.location)} for o in bpy.data.objects]
    return {"objects": objs, "count": len(objs)}


def h_get_object_info(params):
    name = str(params.get("name", ""))
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise ValueError(f"No object named {name!r}")
    return {
        "name": obj.name,
        "type": obj.type,
        "location": list(obj.location),
        "rotation_euler": list(obj.rotation_euler),
        "scale": list(obj.scale),
        "dimensions": list(obj.dimensions),
    }


def h_add_primitive(params):
    kind = str(params.get("kind", "cube")).lower()
    if kind not in PRIMITIVE_ADDERS:
        raise ValueError(f"Unknown primitive kind {kind!r}. Choose from {sorted(PRIMITIVE_ADDERS)}")
    location = _vec3(params, "location", (0.0, 0.0, 0.0))
    rotation = _vec3(params, "rotation", (0.0, 0.0, 0.0))
    scale = _vec3(params, "scale", (1.0, 1.0, 1.0))
    name = params.get("name")

    PRIMITIVE_ADDERS[kind](location=location, rotation=rotation)
    obj = bpy.context.active_object
    obj.scale = scale
    if name:
        obj.name = str(name)[:63]
    return {"name": obj.name, "type": obj.type}


def h_delete_object(params):
    if params.get("confirm") is not True:
        raise ValueError("Refusing to delete without confirm=True - ask the user to confirm first.")
    name = str(params.get("name", ""))
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise ValueError(f"No object named {name!r}")
    bpy.data.objects.remove(obj, do_unlink=True)
    return {"deleted": name}


def h_set_transform(params):
    name = str(params.get("name", ""))
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise ValueError(f"No object named {name!r}")
    loc = _vec3(params, "location", None)
    rot = _vec3(params, "rotation", None)
    scl = _vec3(params, "scale", None)
    if loc is not None:
        obj.location = loc
    if rot is not None:
        obj.rotation_euler = rot
    if scl is not None:
        obj.scale = scl
    return {
        "name": obj.name,
        "location": list(obj.location),
        "rotation": list(obj.rotation_euler),
        "scale": list(obj.scale),
    }


def h_set_material_color(params):
    obj_name = str(params.get("object_name", ""))
    obj = bpy.data.objects.get(obj_name)
    if obj is None:
        raise ValueError(f"No object named {obj_name!r}")
    color = params.get("color")
    if not isinstance(color, (list, tuple)) or len(color) not in (3, 4):
        raise ValueError("'color' must be [r, g, b] or [r, g, b, a], each 0..1")
    r, g, b = (_clamp(float(c), 0.0, 1.0) for c in color[:3])
    a = _clamp(float(color[3]), 0.0, 1.0) if len(color) == 4 else 1.0

    mat_name = params.get("material_name") or f"{obj.name}_material"
    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(name=mat_name)
        mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF") if mat.use_nodes else None
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = (r, g, b, a)
    mat.diffuse_color = (r, g, b, a)

    if obj.data is not None and hasattr(obj.data, "materials"):
        if len(obj.data.materials) == 0:
            obj.data.materials.append(mat)
        else:
            obj.data.materials[0] = mat
    return {"object": obj.name, "material": mat.name, "color": [r, g, b, a]}


LIGHT_KINDS = {"POINT", "SUN", "SPOT", "AREA"}


def h_add_light(params):
    kind = str(params.get("kind", "point")).upper()
    if kind not in LIGHT_KINDS:
        raise ValueError(f"Unknown light kind {kind!r}. Choose from {sorted(LIGHT_KINDS)}")
    location = _vec3(params, "location", (0.0, 0.0, 5.0))
    energy = _clamp(float(params.get("energy", 1000.0)), 0.0, 100000.0)
    color = params.get("color", [1.0, 1.0, 1.0])
    if not isinstance(color, (list, tuple)) or len(color) != 3:
        raise ValueError("'color' must be [r, g, b], each 0..1")
    r, g, b = (_clamp(float(c), 0.0, 1.0) for c in color)
    name = params.get("name")

    light_data = bpy.data.lights.new(name=name or f"{kind.title()}Light", type=kind)
    light_data.energy = energy
    light_data.color = (r, g, b)
    light_obj = bpy.data.objects.new(name=light_data.name, object_data=light_data)
    bpy.context.collection.objects.link(light_obj)
    light_obj.location = location
    return {"name": light_obj.name, "kind": kind}


def h_add_camera(params):
    location = _vec3(params, "location", (0.0, -10.0, 5.0))
    rotation = _vec3(params, "rotation", (1.1, 0.0, 0.0))
    name = params.get("name")
    set_active = bool(params.get("set_active", True))

    cam_data = bpy.data.cameras.new(name=name or "Camera")
    cam_obj = bpy.data.objects.new(name=cam_data.name, object_data=cam_data)
    bpy.context.collection.objects.link(cam_obj)
    cam_obj.location = location
    cam_obj.rotation_euler = rotation
    if set_active:
        bpy.context.scene.camera = cam_obj
    return {"name": cam_obj.name}


def h_point_camera_at(params):
    camera_name = str(params.get("camera_name", ""))
    target_name = str(params.get("target_name", ""))
    cam_obj = bpy.data.objects.get(camera_name)
    if cam_obj is None or cam_obj.type != "CAMERA":
        raise ValueError(f"No camera named {camera_name!r}")
    target_obj = bpy.data.objects.get(target_name)
    if target_obj is None:
        raise ValueError(f"No object named {target_name!r}")

    for c in list(cam_obj.constraints):
        if c.type == "TRACK_TO":
            cam_obj.constraints.remove(c)
    con = cam_obj.constraints.new(type="TRACK_TO")
    con.target = target_obj
    con.track_axis = "TRACK_NEGATIVE_Z"
    con.up_axis = "UP_Y"
    return {"camera": cam_obj.name, "target": target_obj.name}


MODIFIER_KINDS = {"solidify", "subsurf", "mirror", "bevel", "array"}


def h_add_modifier(params):
    obj_name = str(params.get("object_name", ""))
    obj = bpy.data.objects.get(obj_name)
    if obj is None:
        raise ValueError(f"No object named {obj_name!r}")
    kind = str(params.get("kind", "")).lower()
    if kind not in MODIFIER_KINDS:
        raise ValueError(f"Unknown modifier kind {kind!r}. Choose from {sorted(MODIFIER_KINDS)}")

    if kind == "solidify":
        mod = obj.modifiers.new(name="Solidify", type="SOLIDIFY")
        mod.thickness = _clamp(float(params.get("thickness", 0.05)), -10.0, 10.0)
    elif kind == "subsurf":
        mod = obj.modifiers.new(name="Subdivision", type="SUBSURF")
        mod.levels = int(_clamp(params.get("levels", 2), 0, 6))
    elif kind == "mirror":
        mod = obj.modifiers.new(name="Mirror", type="MIRROR")
        axis = str(params.get("axis", "X")).upper()
        if axis not in {"X", "Y", "Z"}:
            raise ValueError("'axis' must be one of X, Y, Z")
        mod.use_axis = (axis == "X", axis == "Y", axis == "Z")
    elif kind == "bevel":
        mod = obj.modifiers.new(name="Bevel", type="BEVEL")
        mod.width = _clamp(float(params.get("width", 0.02)), 0.0, 5.0)
        mod.segments = int(_clamp(params.get("segments", 2), 1, 12))
    else:  # array
        mod = obj.modifiers.new(name="Array", type="ARRAY")
        mod.count = int(_clamp(params.get("count", 2), 1, 100))
        mod.relative_offset_displace = _vec3(params, "relative_offset", (1.0, 0.0, 0.0))

    return {"object": obj.name, "modifier": mod.name, "kind": kind}


def h_duplicate_object(params):
    name = str(params.get("name", ""))
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise ValueError(f"No object named {name!r}")
    new_obj = obj.copy()
    if obj.data is not None:
        new_obj.data = obj.data.copy()
    new_name = params.get("new_name")
    if new_name:
        new_obj.name = str(new_name)[:63]
    offset = _vec3(params, "location_offset", (0.0, 0.0, 0.0))
    new_obj.location = (
        obj.location.x + offset[0],
        obj.location.y + offset[1],
        obj.location.z + offset[2],
    )
    bpy.context.collection.objects.link(new_obj)
    return {"name": new_obj.name, "source": obj.name}


def h_set_world_background(params):
    color = params.get("color", [0.05, 0.05, 0.05])
    if not isinstance(color, (list, tuple)) or len(color) not in (3, 4):
        raise ValueError("'color' must be [r, g, b] or [r, g, b, a], each 0..1")
    r, g, b = (_clamp(float(c), 0.0, 1.0) for c in color[:3])
    a = _clamp(float(color[3]), 0.0, 1.0) if len(color) == 4 else 1.0

    world = bpy.context.scene.world
    if world is None:
        world = bpy.data.worlds.new("World")
        bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs[0].default_value = (r, g, b, a)
    return {"color": [r, g, b, a]}


def _render_to(filename, resolution_x, resolution_y, engine=None):
    scene = bpy.context.scene
    if engine:
        engine = str(engine).upper()
        if engine not in {"CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH"}:
            raise ValueError(f"Unsupported engine {engine!r}")
        scene.render.engine = engine
    scene.render.resolution_x = resolution_x
    scene.render.resolution_y = resolution_y
    out_path = _safe_output_path(filename)
    scene.render.filepath = out_path
    bpy.ops.render.render(write_still=True)
    return out_path


def h_render_scene(params):
    filename = params.get("filename", "render.png")
    resolution_x = int(_clamp(params.get("resolution_x", 1280), 64, 4096))
    resolution_y = int(_clamp(params.get("resolution_y", 720), 64, 4096))
    engine = params.get("engine")
    return {"filepath": _render_to(filename, resolution_x, resolution_y, engine)}


def h_get_scene_preview(params):
    # Stand-in for a live viewport screenshot, which doesn't exist in
    # --background mode: a fast, low-res render instead.
    filename = params.get("filename", "preview.png")
    max_size = int(_clamp(params.get("max_size", 640), 128, 2048))
    return {"filepath": _render_to(filename, max_size, max_size, engine=None)}


def h_save_scene(params):
    if params.get("confirm") is not True:
        raise ValueError("Refusing to overwrite the saved scene without confirm=True - ask the user to confirm first.")
    os.makedirs(DATA_DIR, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=SCENE_PATH)
    return {"saved": SCENE_PATH}


COMMANDS = {
    "get_scene_info": h_get_scene_info,
    "get_object_info": h_get_object_info,
    "add_primitive": h_add_primitive,
    "delete_object": h_delete_object,
    "set_transform": h_set_transform,
    "set_material_color": h_set_material_color,
    "add_light": h_add_light,
    "add_camera": h_add_camera,
    "point_camera_at": h_point_camera_at,
    "add_modifier": h_add_modifier,
    "duplicate_object": h_duplicate_object,
    "set_world_background": h_set_world_background,
    "render_scene": h_render_scene,
    "get_scene_preview": h_get_scene_preview,
    "save_scene": h_save_scene,
}


def _handle_request(req):
    cmd_type = req.get("type", "<missing>")
    params = req.get("params", {}) or {}
    handler = COMMANDS.get(cmd_type)
    if handler is None:
        _log_audit(cmd_type, params, "BLOCKED: not in whitelist")
        return {"status": "error", "message": f"Unknown or disallowed command: {cmd_type!r}"}
    try:
        result = handler(params)
        _log_audit(cmd_type, params, "ok")
        return {"status": "ok", "result": result}
    except Exception as e:
        _log_audit(cmd_type, params, f"error: {e}")
        return {"status": "error", "message": str(e)}


def main():
    if os.path.exists(SCENE_PATH):
        bpy.ops.wm.open_mainfile(filepath=SCENE_PATH)

    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_socket.bind((HOST, PORT))
    server_socket.listen(5)
    print(f"RipperCLI headless bridge listening on {HOST}:{PORT}", flush=True)

    while True:
        conn, _addr = server_socket.accept()
        try:
            buf = b""
            while b"\n" not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
            if not buf.strip():
                continue
            line, _rest = buf.split(b"\n", 1)
            try:
                req = json.loads(line.decode("utf-8"))
                resp = _handle_request(req)
            except Exception as e:
                resp = {"status": "error", "message": f"Bad request: {e}"}
            conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
        finally:
            conn.close()


if __name__ == "__main__":
    main()
