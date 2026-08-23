"""RipperCLI Blender MCP server.

Connects to the RipperCLI Blender addon bridge over a localhost-only TCP
socket and exposes a fixed set of whitelisted Blender operations as MCP
tools. There is deliberately no "execute code" tool here - every action is a
specific, typed function implemented in the addon itself, so nothing this
server sends to Blender can be arbitrary code.
"""

from __future__ import annotations

import json
import socket
from typing import Any, Optional

try:
    from mcp.server.fastmcp import FastMCP  # mcp < 2.0
except ImportError:
    from mcp.server.mcpserver import MCPServer as FastMCP  # mcp >= 2.0

HOST = "127.0.0.1"
PORT = 9876

mcp = FastMCP("rippercli-blender")


def _call(command_type: str, **params: Any) -> dict:
    try:
        with socket.create_connection((HOST, PORT), timeout=15) as sock:
            sock.sendall((json.dumps({"type": command_type, "params": params}) + "\n").encode("utf-8"))
            sock.settimeout(30)
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except ConnectionRefusedError as e:
        raise RuntimeError(
            "Could not reach the Blender bridge on 127.0.0.1:9876. "
            "Open Blender, go to the RipperCLI sidebar tab in the 3D viewport, "
            "and click 'Start RipperCLI Bridge'."
        ) from e

    response = json.loads(buf.decode("utf-8"))
    if response.get("status") != "ok":
        raise RuntimeError(response.get("message", "Unknown error from Blender bridge"))
    return response.get("result", {})


@mcp.tool()
def get_scene_info() -> dict:
    """List every object currently in the Blender scene, with type and location."""
    return _call("get_scene_info")


@mcp.tool()
def get_object_info(name: str) -> dict:
    """Get location, rotation, scale, and dimensions for one named object."""
    return _call("get_object_info", name=name)


@mcp.tool()
def add_primitive(
    kind: str,
    name: Optional[str] = None,
    location: Optional[list[float]] = None,
    rotation: Optional[list[float]] = None,
    scale: Optional[list[float]] = None,
) -> dict:
    """Add a primitive mesh to the scene.

    kind: one of cube, sphere, cylinder, cone, plane, torus, monkey.
    location/rotation: [x, y, z] in Blender units/radians. scale: [x, y, z], default [1, 1, 1].
    """
    return _call(
        "add_primitive",
        kind=kind,
        name=name,
        location=location or [0, 0, 0],
        rotation=rotation or [0, 0, 0],
        scale=scale or [1, 1, 1],
    )


@mcp.tool()
def delete_object(name: str, confirm: bool = False) -> dict:
    """Delete the named object from the scene. Irreversible.

    The bridge refuses this without confirm=True. Never set confirm=True
    on your own judgment - ask the user in chat which object to delete and
    get an explicit yes first, every time.
    """
    return _call("delete_object", name=name, confirm=confirm)


@mcp.tool()
def set_transform(
    name: str,
    location: Optional[list[float]] = None,
    rotation: Optional[list[float]] = None,
    scale: Optional[list[float]] = None,
) -> dict:
    """Move/rotate/scale an existing object. Omit any of the three to leave it unchanged."""
    return _call("set_transform", name=name, location=location, rotation=rotation, scale=scale)


@mcp.tool()
def set_material_color(
    object_name: str, color: list[float], material_name: Optional[str] = None
) -> dict:
    """Set an object's material to a flat color. color is [r, g, b] or [r, g, b, a], each 0..1."""
    return _call("set_material_color", object_name=object_name, color=color, material_name=material_name)


@mcp.tool()
def add_light(
    kind: str = "point",
    name: Optional[str] = None,
    location: Optional[list[float]] = None,
    energy: float = 1000.0,
    color: Optional[list[float]] = None,
) -> dict:
    """Add a light to the scene. kind: one of point, sun, spot, area. energy in watts."""
    return _call(
        "add_light",
        kind=kind,
        name=name,
        location=location or [0, 0, 5],
        energy=energy,
        color=color or [1, 1, 1],
    )


@mcp.tool()
def add_camera(
    name: Optional[str] = None,
    location: Optional[list[float]] = None,
    rotation: Optional[list[float]] = None,
    set_active: bool = True,
) -> dict:
    """Add a camera to the scene. set_active makes it the render camera."""
    return _call(
        "add_camera",
        name=name,
        location=location or [0, -10, 5],
        rotation=rotation or [1.1, 0, 0],
        set_active=set_active,
    )


@mcp.tool()
def point_camera_at(camera_name: str, target_name: str) -> dict:
    """Aim a camera at an object using a Track To constraint."""
    return _call("point_camera_at", camera_name=camera_name, target_name=target_name)


@mcp.tool()
def add_modifier(object_name: str, kind: str, **params: Any) -> dict:
    """Add a non-destructive modifier to an object.

    kind: one of solidify, subsurf, mirror, bevel, array. Extra kwargs are
    kind-specific: solidify(thickness), subsurf(levels), mirror(axis: X/Y/Z),
    bevel(width, segments), array(count, relative_offset=[x,y,z]).
    """
    return _call("add_modifier", object_name=object_name, kind=kind, **params)


@mcp.tool()
def duplicate_object(
    name: str, new_name: Optional[str] = None, location_offset: Optional[list[float]] = None
) -> dict:
    """Duplicate an object (mesh data included), offsetting the copy's location."""
    return _call(
        "duplicate_object", name=name, new_name=new_name, location_offset=location_offset or [0, 0, 0]
    )


@mcp.tool()
def set_world_background(color: Optional[list[float]] = None) -> dict:
    """Set the world/environment background color. color is [r, g, b] or [r, g, b, a], each 0..1."""
    return _call("set_world_background", color=color or [0.05, 0.05, 0.05])


@mcp.tool()
def render_scene(
    filename: str = "render.png",
    resolution_x: int = 1280,
    resolution_y: int = 720,
    engine: Optional[str] = None,
) -> dict:
    """Render the current scene to a PNG, saved under <blend file dir>/rippercli_outputs/.

    engine: optional, one of CYCLES, BLENDER_EEVEE, BLENDER_EEVEE_NEXT, BLENDER_WORKBENCH.
    """
    return _call(
        "render_scene",
        filename=filename,
        resolution_x=resolution_x,
        resolution_y=resolution_y,
        engine=engine,
    )


@mcp.tool()
def get_viewport_screenshot(filename: str = "screenshot.png", max_size: int = 800) -> dict:
    """Capture the current 3D viewport to a PNG, downscaled to max_size on its long edge.

    Only works against the GUI addon bridge (a real viewport exists). Against
    the headless Docker bridge, use get_scene_preview instead.
    """
    return _call("get_viewport_screenshot", filename=filename, max_size=max_size)


@mcp.tool()
def get_scene_preview(filename: str = "preview.png", max_size: int = 640) -> dict:
    """Quick low-res render as a stand-in for a viewport screenshot.

    Only works against the headless Docker bridge, which has no live
    viewport to screenshot. Against the GUI addon bridge, use
    get_viewport_screenshot instead.
    """
    return _call("get_scene_preview", filename=filename, max_size=max_size)


@mcp.tool()
def save_scene(confirm: bool = False) -> dict:
    """Save the current scene to /data/scene.blend, overwriting any prior save.

    Only works against the headless Docker bridge - that's what makes scene
    state survive a container restart. The bridge refuses this without
    confirm=True. Never set confirm=True on your own judgment - ask the
    user in chat first, every time.
    """
    return _call("save_scene", confirm=confirm)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
