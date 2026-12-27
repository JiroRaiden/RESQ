#!/usr/bin/env bash
# Prepare an Ubuntu server and start RESQ. Run from a clone of the repository:
#   sudo deploy/setup.sh resq.example.com
# Without a domain, <ip-with-dashes>.sslip.io resolves to that address, for example
# 13-234-10-20.sslip.io. Safe to run again: existing secrets and data are kept.
set -euo pipefail

site=${1:?usage: sudo deploy/setup.sh <domain>}
cd "$(dirname "$0")"

if ! docker compose version >/dev/null 2>&1; then
  apt-get update -q
  apt-get install -yq docker.io docker-buildx docker-compose-v2
fi

if [ ! -f .env ]; then
  umask 077
  password=$(openssl rand -hex 12)
  cat > .env <<EOF
SITE_ADDRESS=$site
RESQ_PUBLIC_URL=https://$site
RESQ_CONSOLE_PASSWORD=$password
# Keep a copy somewhere safe: without this key the stored personal data cannot be read.
RESQ_SECRET_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
# The judges' evaluator needs these routes. Leave them on until judging ends, 31 January 2027.
ENABLE_EVAL_HOOKS=true
EOF
  echo "Secrets were written to deploy/.env. Read the console password there."
elif ! grep -qxF "SITE_ADDRESS=$site" .env; then
  echo "deploy/.env already names another site. Edit it there, then run this again." >&2
  exit 1
fi

docker compose up -d --build --wait
docker compose up -d --force-recreate --no-deps caddy  # it does not notice an updated Caddyfile
if ! curl -fsS -o /dev/null --max-time 10 --retry 20 --retry-delay 2 --retry-all-errors "https://$site/healthz" 2>/dev/null; then
  echo "RESQ started, but https://$site does not answer yet. Check ports 80 and 443, then: docker compose -f deploy/compose.yaml logs caddy" >&2
  exit 1
fi
echo "RESQ is running. Next: python3 deploy/check.py https://$site"
