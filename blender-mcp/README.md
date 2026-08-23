# RipperCLI Blender MCP (safe mode)

A from-scratch Blender MCP integration with **no code-execution tool**. The
model can only call a fixed, whitelisted set of named operations (add a
shape, move/color/delete an object, render, screenshot). Nothing here ever
calls `exec()`/`eval()` on data received over the wire.

Two pieces:

- `addon/rippercli_mcp_addon.py` — installed inside Blender. Opens a TCP
  socket bound to `127.0.0.1:9876` only (not reachable from your network)
  and dispatches to a fixed dict of handler functions.
- `server/server.py` — a small MCP server (stdio transport) that Claude
  talks to. It forwards each MCP tool call to the addon over that same
  localhost socket.

## 1. Install the Blender addon

1. In Blender: `Edit > Preferences > Add-ons > Install...`
2. Pick `blender-mcp/addon/rippercli_mcp_addon.py`.
3. Enable the "RipperCLI MCP Bridge (Safe Mode)" checkbox.
4. In the 3D viewport, open the sidebar (`N` key) and select the
   **RipperCLI** tab.
5. Click **Start RipperCLI Bridge**. Status should say "Running" on
   `127.0.0.1:9876`.

You need to click Start each time you open Blender — it does not
autostart, so nothing is listening unless you deliberately turn it on.

## 2. Install the MCP server's Python deps

```bash
cd blender-mcp/server
pip install -r requirements.txt
```

## 3. Point Claude at it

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

Restart the client. With Blender open and the bridge started, the model
now has these tools: `get_scene_info`, `get_object_info`, `add_primitive`,
`delete_object`, `set_transform`, `set_material_color`, `render_scene`,
`get_viewport_screenshot`.

## Why this is safe by construction

- **No arbitrary code path.** The addon's command table (`COMMANDS` in
  `rippercli_mcp_addon.py`) only contains the eight handlers above. There is
  no "run this Python" entry, so there is nothing for a prompt injection to
  weaponize into filesystem/network access, even if the model itself gets
  tricked by malicious content elsewhere in a conversation.
- **Localhost only.** The socket binds to `127.0.0.1`, not `0.0.0.0` — it
  is invisible to anything outside your machine, no port-forwarding or
  firewall rule needed.
- **Output paths are sandboxed.** `render_scene` and
  `get_viewport_screenshot` strip any directory component off the filename
  you pass and always write inside `<blend file dir>/rippercli_outputs/` —
  a model can't make Blender write a file somewhere else on disk.
- **Inputs are validated, not interpolated.** Every handler type-checks and
  clamps its parameters (vectors must be 3 floats, colors clamp to 0..1,
  resolutions clamp to a sane range) before touching `bpy`. Nothing from
  the request is ever formatted into a string that gets executed.
