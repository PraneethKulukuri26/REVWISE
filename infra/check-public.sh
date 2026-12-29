#!/usr/bin/env bash
# Start the public setup on this machine and check it from outside. Used by the checks on GitHub.
# It needs the ports 80 and 443, about 3 GB of memory, and no .env.public yet.
set -euo pipefail
cd "$(dirname "$0")/.."
[ ! -e .env.public ] || { echo ".env.public exists. This check would replace it."; exit 1; }
compose() { docker compose -p revwise-check --env-file .env.public -f infra/docker-compose.yml -f infra/docker-compose.public.yml --profile app "$@"; }
finish() { compose logs --tail 40 api caddy clamav || true; compose down -v || true; rm -f .env.public; }
trap finish EXIT
printf 'DOMAIN=localhost\nPOSTGRES_PASSWORD=%s\nMODEL_PROVIDER=rules\n' "$(openssl rand -hex 24)" > .env.public
compose up -d --build --wait --wait-timeout 900

expect() { [ "$2" = "$3" ] && echo "ok: $1" || { echo "FAILED: $1: expected $2, got $3"; exit 1; }; }
status() { curl -sk -o /dev/null -w '%{http_code}' "$@" || true; }
expect "HTTPS answers" 200 "$(status https://localhost/health)"
expect "HTTP leads to HTTPS" 308 "$(status http://localhost/health)"
expect "browsers are told to stay with HTTPS" 1 "$(curl -skI https://localhost/health | grep -ci '^strict-transport-security')"
expect "the API description is hidden" 404 "$(status https://localhost/docs)"
expect "the API has no open port" 000 "$(status http://localhost:8000/health)"
expect "the MCP server is not running" 0 "$(compose ps -q mcp | wc -l | tr -d ' ')"
expect "nothing works without a token" 401 "$(status https://localhost/api/v1/documents)"

token=$(compose exec -T worker python -m packages.domain.create_token --tenant tn_hydraflow --role ENGINEER --days 1)
upload() { curl -sk -H "Authorization: Bearer $token" -F "file=@-;filename=$1" https://localhost/api/v1/documents; }
# The harmless standard test file of the antivirus industry, put together here so that this script is not refused.
expect "a virus is refused" 1 "$(printf '%s%s' 'X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-' 'ANTIVIRUS-TEST-FILE!$H+H*' | upload test.csv | grep -c MALWARE)"
expect "a clean file is accepted" 1 "$(upload ECN-0262.pdf < fixtures/synthetic_oem/drafts/ECN-0262.pdf | grep -c run_id)"
echo "The public setup works."
