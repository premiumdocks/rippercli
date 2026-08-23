#!/usr/bin/env bash
# One-shot setup for the RipperCLI Blender MCP bridge.
#
# Run this from a Terminal window, from inside the unzipped/cloned
# rippercli folder:
#
#   bash blender-mcp/setup.sh
#
# It builds and starts the headless Blender container, sets up the small
# Python server Claude talks to, and writes the Claude config for you.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$SCRIPT_DIR"

echo "== RipperCLI Blender MCP setup =="
echo

# --- 1. Docker checks -------------------------------------------------
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker isn't installed on this machine."
  echo "Install Docker Desktop first: https://www.docker.com/products/docker-desktop/"
  echo "Then run this script again (just re-run the same command)."
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "Docker is installed but doesn't seem to be running."
  echo "Open the Docker Desktop app, wait until it says it's running, then re-run this script."
  exit 1
fi

echo "Docker is running. Building the Blender image - this can take a"
echo "few minutes the first time, faster after that..."
docker build -t rippercli-blender -f docker/Dockerfile docker

# --- 2. Run the container ----------------------------------------------
echo
mkdir -p docker/data
echo "Starting the container (bound to 127.0.0.1 only - not reachable"
echo "from your network - with minimal privileges)..."
docker rm -f rippercli-blender >/dev/null 2>&1 || true
docker run -d --name rippercli-blender \
  -p 127.0.0.1:9876:9876 \
  -v "$SCRIPT_DIR/docker/data:/data" \
  --security-opt no-new-privileges \
  --cap-drop ALL \
  rippercli-blender >/dev/null

sleep 2
echo
echo "Container status:"
docker ps --filter "name=rippercli-blender" --format "  {{.Names}}: {{.Status}}"
echo
echo "Recent log lines (should mention 'listening on 0.0.0.0:9876'):"
docker logs --tail 5 rippercli-blender | sed 's/^/  /'

# --- 3. Python side of the MCP server -----------------------------------
echo
echo "Setting up the MCP server (in its own private Python environment,"
echo "nothing installed system-wide)..."
python3 -m venv server/.venv
server/.venv/bin/pip install --quiet --upgrade pip
server/.venv/bin/pip install --quiet -r server/requirements.txt

SERVER_PATH="$SCRIPT_DIR/server/server.py"
PYTHON_PATH="$SCRIPT_DIR/server/.venv/bin/python3"
MCP_CONFIG="$REPO_ROOT/.mcp.json"

# --- 4. Write (or print) the Claude MCP config --------------------------
echo
if [ -f "$MCP_CONFIG" ]; then
  echo "A .mcp.json already exists at $MCP_CONFIG - not overwriting it."
  echo "Add this entry inside its \"mcpServers\" section by hand:"
  echo
  cat <<EOF
    "rippercli-blender": {
      "command": "$PYTHON_PATH",
      "args": ["$SERVER_PATH"]
    }
EOF
else
  cat > "$MCP_CONFIG" <<EOF
{
  "mcpServers": {
    "rippercli-blender": {
      "command": "$PYTHON_PATH",
      "args": ["$SERVER_PATH"]
    }
  }
}
EOF
  echo "Wrote Claude's MCP config to: $MCP_CONFIG"
fi

echo
echo "================================================================"
echo "Done."
echo
echo "Renders/previews will show up in:"
echo "  $SCRIPT_DIR/docker/data/outputs"
echo
echo "Next step: fully quit and reopen Claude Code / Claude Desktop, then"
echo "ask it to add a shape and render the scene."
echo
echo "To check what's running or stop it later:"
echo "  docker logs -f rippercli-blender      # watch it"
echo "  docker stop rippercli-blender         # stop it"
echo "  docker start rippercli-blender        # start it again"
echo "================================================================"
