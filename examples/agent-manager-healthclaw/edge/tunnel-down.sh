#!/usr/bin/env bash
# tunnel-down.sh - stop the edge and the tunnel, and forget the URL and key.
set -euo pipefail
cd "$(dirname "$0")"; source ../lib.sh
EDGE_KEY=x MCP_AUTH_TOKEN=x docker compose -p healthclaw-edge down
rm -f "$STATE_DIR/tunnel_url" "$STATE_DIR/edge.key" "$STATE_DIR/mcp-upstream.env"
