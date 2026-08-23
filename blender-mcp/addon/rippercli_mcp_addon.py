bl_info = {
    "name": "RipperCLI MCP Bridge (Safe Mode)",
    "author": "rippercli",
    "version": (1, 0, 0),
    "blender": (3, 0, 0),
    "location": "View3D > Sidebar > RipperCLI",
    "description": "Localhost-only command bridge for MCP control. Fixed whitelist of operations only - no arbitrary code execution.",
    "category": "Interface",
}

import bpy
import datetime
import json
import os
import queue
import socket
import threading

HOST = "127.0.0.1"
PORT = 9876

# Commands that mutate/destroy something irreversible from the user's chair.
# The bridge itself refuses these unless the request carries confirm=True -
# server.py never sets that without the model asking the user in chat first.
CONFIRM_REQUIRED = {"delete_object"}


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _output_dir():
    blend_dir = os.path.dirname(bpy.data.filepath) if bpy.data.filepath else bpy.app.tempdir
    out_dir = os.path.join(blend_dir, "rippercli_outputs")
    os.makedirs(out_dir, exist_ok=True)
    return out_dir


def _safe_output_path(filename):
    filename = os.path.basename(str(filename)) or "output.png"
    return os.path.join(_output_dir(), filename)


def _log_audit(cmd_type, params, outcome):
    """Append every command attempt - allowed, blocked, or errored - to a
    plain-text log so nothing runs invisibly. Never raises."""
    try:
        line = f"{datetime.datetime.now().isoformat()} | {cmd_type} | {outcome} | {json.dumps(params, default=str)}\n"
        with open(os.path.join(_output_dir(), "audit.log"), "a", encoding="utf-8") as f:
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


# ---------------------------------------------------------------------------
# Whitelisted command handlers. Every one of these is a specific, typed
# operation - there is deliberately no "run this code" handler.
# ---------------------------------------------------------------------------

def h_get_scene_info(params):
    objs = [
        {"name": o.name, "type": o.type, "location": list(o.location)}
        for o in bpy.data.objects
    ]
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


def h_render_scene(params):
    filename = params.get("filename", "render.png")
    resolution_x = int(_clamp(params.get("resolution_x", 1280), 64, 4096))
    resolution_y = int(_clamp(params.get("resolution_y", 720), 64, 4096))
    engine = params.get("engine")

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
    return {"filepath": out_path}


def h_get_viewport_screenshot(params):
    filename = params.get("filename", "screenshot.png")
    max_size = int(_clamp(params.get("max_size", 800), 128, 2048))
    out_path = _safe_output_path(filename)

    area = next((a for a in bpy.context.screen.areas if a.type == "VIEW_3D"), None)
    if area is None:
        raise RuntimeError("No 3D viewport available to screenshot")
    with bpy.context.temp_override(area=area):
        bpy.ops.screen.screenshot_area(filepath=out_path)

    img = bpy.data.images.load(out_path)
    try:
        w, h = img.size
        if w > max_size or h > max_size:
            scale = max_size / max(w, h)
            img.scale(int(w * scale), int(h * scale))
            img.filepath_raw = out_path
            img.file_format = "PNG"
            img.save()
    finally:
        bpy.data.images.remove(img)
    return {"filepath": out_path}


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
    "get_viewport_screenshot": h_get_viewport_screenshot,
}


# ---------------------------------------------------------------------------
# Localhost-only socket server. bpy calls must happen on Blender's main
# thread, so the network thread only parses/queues requests; a bpy.app.timer
# drains the queue and runs the actual handler.
# ---------------------------------------------------------------------------

class RipperCLIBridgeServer:
    def __init__(self, port=PORT):
        self.port = port
        self.server_socket = None
        self.running = False
        self.accept_thread = None
        self.command_queue = queue.Queue()

    def start(self):
        if self.running:
            return
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_socket.bind((HOST, self.port))
        self.server_socket.listen(5)
        self.server_socket.settimeout(0.5)
        self.running = True
        self.accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.accept_thread.start()

    def stop(self):
        self.running = False
        if self.server_socket is not None:
            try:
                self.server_socket.close()
            except OSError:
                pass
            self.server_socket = None

    def _accept_loop(self):
        while self.running:
            try:
                conn, _addr = self.server_socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._client_loop, args=(conn,), daemon=True).start()

    def _client_loop(self, conn):
        conn.settimeout(30)
        buf = b""
        try:
            while self.running:
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        self._handle_line(conn, line)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handle_line(self, conn, line):
        done = threading.Event()
        holder = {}

        def job():
            cmd_type = "<unparsed>"
            params = {}
            try:
                request_data = json.loads(line.decode("utf-8"))
                cmd_type = request_data.get("type", "<missing>")
                params = request_data.get("params", {}) or {}
                handler = COMMANDS.get(cmd_type)
                if handler is None:
                    _log_audit(cmd_type, params, "BLOCKED: not in whitelist")
                    raise ValueError(f"Unknown or disallowed command: {cmd_type!r}")
                result = handler(params)
                _log_audit(cmd_type, params, "ok")
                holder["response"] = {"status": "ok", "result": result}
            except Exception as e:
                _log_audit(cmd_type, params, f"error: {e}")
                holder["response"] = {"status": "error", "message": str(e)}
            finally:
                done.set()

        self.command_queue.put(job)
        done.wait(timeout=30)
        response = holder.get("response", {"status": "error", "message": "timeout waiting for Blender main thread"})
        try:
            conn.sendall((json.dumps(response) + "\n").encode("utf-8"))
        except OSError:
            pass


_server = RipperCLIBridgeServer()


def _drain_queue():
    try:
        while True:
            job = _server.command_queue.get_nowait()
            job()
    except queue.Empty:
        pass
    return 0.05 if _server.running else None


class RIPPERCLI_OT_start_server(bpy.types.Operator):
    bl_idname = "rippercli.start_server"
    bl_label = "Start RipperCLI Bridge"

    def execute(self, context):
        try:
            _server.start()
            if not bpy.app.timers.is_registered(_drain_queue):
                bpy.app.timers.register(_drain_queue)
        except OSError as e:
            self.report({"ERROR"}, f"Could not start server: {e}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"RipperCLI bridge listening on {HOST}:{_server.port}")
        return {"FINISHED"}


class RIPPERCLI_OT_stop_server(bpy.types.Operator):
    bl_idname = "rippercli.stop_server"
    bl_label = "Stop RipperCLI Bridge"

    def execute(self, context):
        _server.stop()
        self.report({"INFO"}, "RipperCLI bridge stopped")
        return {"FINISHED"}


class RIPPERCLI_PT_panel(bpy.types.Panel):
    bl_label = "RipperCLI MCP Bridge"
    bl_idname = "RIPPERCLI_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "RipperCLI"

    def draw(self, context):
        layout = self.layout
        layout.label(text=f"Status: {'Running' if _server.running else 'Stopped'}")
        layout.label(text=f"{HOST}:{_server.port} (localhost only)")
        layout.operator("rippercli.start_server", icon="PLAY")
        layout.operator("rippercli.stop_server", icon="PAUSE")


classes = (
    RIPPERCLI_OT_start_server,
    RIPPERCLI_OT_stop_server,
    RIPPERCLI_PT_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    _server.stop()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
