#!/usr/bin/env bash
# One-time removal of first-attempt resources the new stack cannot adopt. Runs in the apply job
# (after approval) and does nothing once vnet-wlagent-ix-stg is gone.
#   cae-wlagent-stg       no VNet integration (cannot be added later) -> Terraform re-creates it
#   vnet-wlagent-ix-stg   indexer-only /24 VNet; the NAT gateway must move to the stack VNet
#   role assignments of id-wlagent-stg -> Terraform re-creates them
# Every resource it touches must carry azstack-project=wlagent; otherwise it stops before any change.
#   infra/legacy-cleanup.sh <resource-group> [--dry]
set -euo pipefail
RG=$1 DRY=${2:-}
P=wlagent

run() {
  if [ "$DRY" = --dry ]; then echo "[dry] $*"; else "$@"; fi
}

id_of() { # <type> <name>
  az resource show -g "$RG" --resource-type "$1" -n "$2" --query id -o tsv 2>/dev/null || true
}

require_tag() {
  local tag
  tag=$(az resource show --ids "$1" --query "tags.\"azstack-project\"" -o tsv)
  if [ "$tag" != "$P" ]; then
    echo "refusing: $1 is tagged azstack-project='$tag', not $P"
    exit 1
  fi
}

VNET=$(id_of Microsoft.Network/virtualNetworks "vnet-$P-ix-stg")
if [ -z "$VNET" ]; then
  echo "legacy-cleanup: nothing to do"
  exit 0
fi
CAE=$(id_of Microsoft.App/managedEnvironments "cae-$P-stg")
ST=$(id_of Microsoft.Storage/storageAccounts "st${P}stg7311")
UAMI=$(id_of Microsoft.ManagedIdentity/userAssignedIdentities "id-$P-stg")

# Check all targets first, change nothing until every one passes.
for id in "$VNET" $CAE $ST $UAMI; do require_tag "$id"; done
echo "tag check passed: all targets are $P"

# Storage service-endpoint rules point at the old subnet; drop them first.
if [ -n "$ST" ]; then
  SN=$(az storage account network-rule list -g "$RG" -n "st${P}stg7311" --query "virtualNetworkRules[].virtualNetworkResourceId" -o tsv)
  for sn in $SN; do
    run az storage account network-rule remove -g "$RG" -n "st${P}stg7311" --subnet "$sn" -o none
  done
fi

if [ -n "$CAE" ] && [ -z "$(az containerapp env show --ids "$CAE" --query properties.vnetConfiguration.infrastructureSubnetId -o tsv)" ]; then
  echo "delete $CAE (no VNet integration)"
  run az containerapp env delete --ids "$CAE" --yes -o none
fi

echo "delete $VNET"
run az network vnet delete --ids "$VNET" -o none

if [ -n "$UAMI" ]; then
  PID=$(az identity show --ids "$UAMI" --query principalId -o tsv)
  # --assignee needs a Graph lookup the CI identity cannot do; filter by principalId instead.
  RAS=$(az role assignment list --all --query "[?principalId=='$PID'].id" -o tsv)
  for ra in $RAS; do
    echo "delete role assignment $ra"
    run az role assignment delete --ids "$ra" -o none
  done
fi
