#!/usr/bin/env bash
# tunnel-up.sh - start the key-gated edge and a Cloudflare quick tunnel to it, prove the key gate
# from the public URL, and save the address for 04-mcp-proxy.sh and 08b in .state/mcp-upstream.env (0600). The MCP
# server's bearer comes from 00-healthclaw.sh, or from MCP_AUTH_TOKEN for your own. Secrets are never printed.
set -euo pipefail
cd "$(dirname "$0")"; source ../lib.sh
need docker curl openssl
: "${MCP_AUTH_TOKEN:=${HEALTHCLAW_MCP_TOKEN:-}}"; export MCP_AUTH_TOKEN
[ -n "$MCP_AUTH_TOKEN" ] || die "run ../00-healthclaw.sh, or set MCP_AUTH_TOKEN to the MCP server's MCP_AUTH_TOKEN"
DC=(docker compose -p healthclaw-edge -f docker-compose.yml)
[ "$HEALTHCLAW_LOCAL" != true ] || DC+=(-f docker-compose.healthclaw.yml)
[ -s "$STATE_DIR/edge.key" ] || (umask 077; openssl rand -hex 24 >"$STATE_DIR/edge.key")
export EDGE_KEY; EDGE_KEY="$(cat "$STATE_DIR/edge.key")"
"${DC[@]}" up -d edge tunnel
URL=""
for _ in $(seq 1 60); do
  URL="$("${DC[@]}" logs --no-color tunnel 2>&1 | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -1 || true)"
  [ -z "$URL" ] || break; sleep 2
done
[ -n "$URL" ] || die "no trycloudflare.com URL in the tunnel log"
(umask 077; printf '%s' "$URL" >"$STATE_DIR/tunnel_url")
# A fresh quick-tunnel name takes a moment to appear in DNS, and a resolver that is asked too early caches the miss.
# Wait for it on public DNS, then pin that address for the checks below.
HOST="${URL#https://}"; IP=""; RES=()
if command -v dig >/dev/null 2>&1; then
  for _ in $(seq 1 45); do IP="$(dig +short "$HOST" @1.1.1.1 2>/dev/null | grep -E '^[0-9.]+$' | head -1 || true)"; [ -z "$IP" ] || break; sleep 2; done
  [ -n "$IP" ] || die "$HOST did not appear in public DNS; take the tunnel down: ./tunnel-down.sh"
  RES=(--resolve "$HOST:443:$IP")
fi
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"tunnel-up","version":"1"}}}'
code() { local h=(); [ -z "${2:-}" ] || h=(-H "X-Edge-Key: $2"); curl -s -o /dev/null -w '%{http_code}' --max-time 20 ${RES[@]+"${RES[@]}"} -X POST "$URL$1" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' ${h[@]+"${h[@]}"} -d "$INIT" || true; }
for _ in $(seq 1 45); do [ "$(code /healthclaw-mcp/mcp)" = 401 ] && break; sleep 2; done
fail=0
chk() { local got; got="$(code "$2" "$3")"; if [ "$got" = "$4" ]; then echo "PASS  $1 -> HTTP $got"; else echo "FAIL  $1 -> HTTP $got (expected $4)"; fail=1; fi; }
chk "no key        " /healthclaw-mcp/mcp ""          401
chk "wrong key     " /healthclaw-mcp/mcp wrong-key   401
chk "right key     " /healthclaw-mcp/mcp "$EDGE_KEY" 200
chk "other path    " /r6/fhir/Patient    "$EDGE_KEY" 404
chk "root          " /                   "$EDGE_KEY" 404
chk "public healthz" /healthz            ""          404
chk "model, no key " /mock-llm/v1/messages ""       401
[ "$fail" = 0 ] || die "the key gate is not as expected; take the tunnel down: ./tunnel-down.sh"
(umask 077; printf 'HEALTHCLAW_MCP_PUBLIC_URL=%s\nMCP_UPSTREAM_AUTH_HEADER=X-Edge-Key\nMCP_UPSTREAM_AUTH_VALUE=%s\n' \
  "$URL/healthclaw-mcp/mcp" "$EDGE_KEY" >"$STATE_DIR/mcp-upstream.env")
echo
echo "MCP upstream: $URL/healthclaw-mcp/mcp (saved in .state/mcp-upstream.env for 04 and 08b)"
echo "Next: ../01-login-project.sh (or, after a new tunnel, ../02-llm-provider.sh and ../04-mcp-proxy.sh again). When you finish: ./tunnel-down.sh"
