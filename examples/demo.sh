#!/usr/bin/env bash
# A five-minute look at Tidewater S3 that needs no AWS account: every step is offline.
#   examples/demo.sh          (with `tw-s3` installed)
#   TW_S3="$PWD/.venv/bin/tw-s3" examples/demo.sh   (from a working copy, after uv sync)
# It works in a new temporary folder and leaves nothing behind.
set -uo pipefail
TW_S3=${TW_S3:-tw-s3}
DEMO=$(mktemp -d)
SERVE=""      # known to the trap from the start: with set -u it would stop there and leave the folder
trap 'kill "$SERVE" 2>/dev/null; rm -rf "$DEMO"' EXIT
cd "$DEMO" || exit 1

step() { printf '\n$ %s\n' "$*"; "$@"; }
t() { printf '\n$ tw-s3 %s\n' "$*"; $TW_S3 "$@"; }

cat > demo.toml <<'TOML'
regions = ["us-east-1", "eu-west-1"]
layouts = { lake = ["landing=30", "curated"] }
token_file = "./console.token"
state_dir = "./state"
tag_rules_file = "./tags.toml"
serve_port = 21199
TOML
export TW_S3_SETTINGS=demo.toml

echo "# 1. Which regions, and what each can make (no KMS key yet: confidential is not offered)"
t regions

echo; echo "# 2. Plan a bucket without AWS: what it does, saved as a sealed plan file"
t new --offline --owner sales --project crm --description "Nightly CRM exports" --environment dev --sensitivity internal --code a7f3 \
  --retention standard --layout lake --plan-file plan.json

echo; echo "# 3. A plan file changed by hand is refused before anything reaches AWS"
sed -i.bak 's/"Days": 365/"Days": 3650/' plan.json
t apply plan.json

echo; echo "# 4. A request that breaks a rule is refused, with the reason per field"
t new --offline --owner Sales! --project crm --environment dev --sensitivity confidential --retention 9999

echo; echo "# 5. What the tool needs in an account: its narrow role, a key per region (dry run)"
t setup --offline --kms

echo; echo "# 6. Plugging into the free console (dry run; no console runs here)"
t install --console-url http://127.0.0.1:9

echo; echo "# 7. The /v1/ service a console draws its pages from (open mode: this machine only)"
$TW_S3 serve --open >serve.log 2>&1 &
SERVE=$!
for _ in $(seq 1 50); do curl -fs http://127.0.0.1:21199/v1/health >/dev/null 2>&1 && break; sleep 0.2; done
step curl -s http://127.0.0.1:21199/v1/health; echo
printf '\n$ curl -s http://127.0.0.1:21199/v1/plugin.json | head -c 300\n'
curl -s http://127.0.0.1:21199/v1/plugin.json | head -c 300; echo " ..."
kill "$SERVE" 2>/dev/null; wait "$SERVE" 2>/dev/null

echo; echo "# 8. The nightly check, as a systemd user timer (written out, never installed for you)"
t schedule
