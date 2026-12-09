#!/usr/bin/env bash
# Create .env from .env.example with a fresh random value for every secret.
# Does nothing if .env already exists, so it never rotates a running stack's
# secrets. Secret values are never printed.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  echo ".env already exists; leaving it alone."
  exit 0
fi

cp .env.example .env
for key in POSTGRES_PASSWORD STEP_UP_SECRET INTERNAL_TOKEN_MINT_SECRET \
           AGENT_RUN_RECONCILE_SECRET OAUTH_SECRET MCP_AUTH_TOKEN; do
  value=$(openssl rand -hex 24)
  sed -i.bak "s|^${key}=.*|${key}=${value}|" .env
done
rm -f .env.bak
chmod 600 .env
echo "Wrote .env with generated secrets."
