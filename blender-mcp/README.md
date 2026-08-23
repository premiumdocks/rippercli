# RipperCLI Blender MCP (safe mode)

A from-scratch Blender MCP integration with **no code-execution tool**. The
model can only call a fixed, whitelisted set of named operations (add a
shape, move/color/delete an object, render, screenshot). Nothing here ever
calls `exec()`/`eval()` on data received over the wire.

Two ways to run the Blender side — pick one:

- **`docker/` — fully headless, containerized (recommended if this isn't
  your own machine).** Blender runs entirely inside a container with no
  window at all. Blender itself never touches the host — only the `/data`
  volume you mount in and the one port you publish are reachable. No live
  viewport; you interact purely through renders/previews.
- **`addon/` — GUI addon installed directly in Blender.** Lets you see and
  orbit the live viewport while the model works, but Blender then runs
  as a normal process on your host, not contained.

Either way, `server/server.py` is the same piece: a small MCP server that
Claude talks to, which forwards each tool call to whichever bridge you're
running over a localhost-only socket.

## Option A: Headless in Docker

1. Build the image:
   ```bash
   docker build -t rippercli-blender -f blender-mcp/docker/Dockerfile blender-mcp/docker
   ```
2. Run it, publishing the port to `127.0.0.1` only (never `0.0.0.0`) and
   mounting a local folder for the persisted scene + renders:
   ```bash
   mkdir -p blender-mcp/docker/data
   docker run -d --name rippercli-blender \
     -p 127.0.0.1:9876:9876 \
     -v "$(pwd)/blender-mcp/docker/data:/data" \
     --security-opt no-new-privileges \
     --cap-drop ALL \
     rippercli-blender
   ```
   `--cap-drop ALL` and `--security-opt no-new-privileges` strip Linux
   capabilities and block privilege-escalation inside the container — extra
   hardening on top of the container boundary itself. Check logs with
   `docker logs -f rippercli-blender`; it should print
   `RipperCLI headless bridge listening on 0.0.0.0:9876` (that's the
   container's internal view — only `127.0.0.1:9876` is reachable from your
   host, per the `-p` mapping above).
3. Renders/previews land in `blender-mcp/docker/data/outputs/` on your host.
   `save_scene` writes `blender-mcp/docker/data/scene.blend`, which is
   auto-loaded next time the container starts, so work survives a restart.

**I could not build or run this image in this session** — no Docker daemon
was available in the sandbox I built it in. The Dockerfile and Python are
syntax-checked and the wire protocol is tested against a stub, but the
first real `docker build && docker run` needs to happen on your end. If
`blender` (the Ubuntu package) turns out to be too old for something you
need, or Xvfb complains, tell me the error and I'll adjust the Dockerfile.

Tools available on this backend: `get_scene_info`, `get_object_info`,
`add_primitive`, `delete_object`, `set_transform`, `set_material_color`,
`add_light`, `add_camera`, `point_camera_at`, `add_modifier`,
`duplicate_object`, `set_world_background`, `render_scene`,
`get_scene_preview`, `save_scene`.
(`get_viewport_screenshot` will error here — there's no viewport in
headless mode; use `get_scene_preview` instead.)

## Option B: GUI addon on your host

1. In Blender: `Edit > Preferences > Add-ons > Install...`
2. Pick `blender-mcp/addon/rippercli_mcp_addon.py`.
3. Enable the "RipperCLI MCP Bridge (Safe Mode)" checkbox.
4. In the 3D viewport, open the sidebar (`N` key) and select the
   **RipperCLI** tab.
5. Click **Start RipperCLI Bridge**. Status should say "Running" on
   `127.0.0.1:9876`.

You need to click Start each time you open Blender — it does not
autostart, so nothing is listening unless you deliberately turn it on.

Tools available on this backend: `get_scene_info`, `get_object_info`,
`add_primitive`, `delete_object`, `set_transform`, `set_material_color`,
`add_light`, `add_camera`, `point_camera_at`, `add_modifier`,
`duplicate_object`, `set_world_background`, `render_scene`,
`get_viewport_screenshot`.
(`get_scene_preview` and `save_scene` are headless-only; they'll error
against this backend.)

## Install the MCP server's Python deps

```bash
cd blender-mcp/server
pip install -r requirements.txt
```

## Point Claude at it

Add to your MCP client config (Claude Code: `.mcp.json` in the project,
or Claude Desktop's config file):

```json
{
  "mcpServers": {
    "rippercli-blender": {
      "command": "python",
      "args": ["/absolute/path/to/blender-mcp/server/server.py"]
    }
  }
}
```

Restart the client. With whichever bridge you chose running, the model
now has the matching tool list from above.

## Why this is safe by construction

- **No arbitrary code path.** Both bridges' command tables (`COMMANDS` in
  `rippercli_mcp_addon.py` / `headless_bridge.py`) only contain the
  handlers listed above. There is no "run this Python" entry, so there is
  nothing for a prompt injection to weaponize into filesystem/network
  access, even if the model itself gets tricked by malicious content
  elsewhere in a conversation.
- **Localhost only.** The socket binds to `127.0.0.1` (host) /
  `0.0.0.0` (inside the container, published as `127.0.0.1` on the host) —
  never reachable from your network, no port-forwarding or firewall rule
  needed.
- **Docker adds a second boundary.** With Option A, even in the worst case
  where a bug let something misbehave inside Blender, it's contained to a
  throwaway container with `--cap-drop ALL` and no elevated privileges —
  it doesn't touch your host filesystem outside the one `/data` mount you
  chose.
- **Output paths are sandboxed.** Render/preview handlers strip any
  directory component off the filename you pass and always write inside a
  fixed output folder — a model can't make Blender write a file somewhere
  else on disk.
- **Inputs are validated, not interpolated.** Every handler type-checks and
  clamps its parameters (vectors must be 3 floats, colors clamp to 0..1,
  resolutions clamp to a sane range) before touching `bpy`. Nothing from
  the request is ever formatted into a string that gets executed.
- **Every command is logged, allowed or not.** Each bridge writes an
  append-only `audit.log` (next to renders: `<blend dir>/rippercli_outputs/`
  for the GUI addon, `/data/audit.log` for Docker) recording every command
  attempt with a timestamp, its parameters, and the outcome - `ok`,
  `BLOCKED: not in whitelist`, or the error text. Nothing runs invisibly;
  `tail -f` that file any time to see exactly what's been requested.
- **Destructive ops need explicit confirmation.** `delete_object` (both
  backends) and `save_scene` (Docker, since it overwrites the persisted
  file) are refused by the bridge itself unless the request carries
  `confirm=True`. `server.py`'s tool descriptions tell the model to only
  ever set that after asking you in chat and getting a yes - and even if
  the model ignored that, the bridge would still refuse without it.
