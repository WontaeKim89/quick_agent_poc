#!/usr/bin/env bash
# Upload source documents to the indexer Storage (private endpoints only) from a workstation.
# Source docs are not in the repo (data/ is gitignored), so this cannot run in GitHub Actions.
# Opens public access for this machine's IP only, uploads, then closes it again (trap).
#   infra/upload-docs.sh <resource-group> <local-dir> [prefix]
set -euo pipefail
RG=$1 SRC=$2 PREFIX=${3:-}
ST=stwlagentstg7311
IP=$(curl -s https://api.ipify.org)

close() {
  az storage account network-rule remove -g "$RG" -n "$ST" --ip-address "$IP" -o none 2>/dev/null || true
  az storage account update -g "$RG" -n "$ST" --public-network-access Disabled -o none
  echo "storage closed"
}
trap close EXIT

az storage account update -g "$RG" -n "$ST" --public-network-access Enabled --default-action Deny -o none
az storage account network-rule add -g "$RG" -n "$ST" --ip-address "$IP" -o none
sleep 30 # firewall rules take a moment to apply
az storage blob upload-batch --auth-mode login --account-name "$ST" -d docs \
  --destination-path "$PREFIX" -s "$SRC" --overwrite -o none
echo "uploaded $(ls "$SRC" | wc -l | tr -d ' ') files to docs/$PREFIX"
