#!/usr/bin/env bash
# One-time removal of first-attempt resources the new stack cannot adopt. Runs in the apply job
# (after approval) and does nothing once vnet-wlagent-ix-stg is gone. Deletes only resources
# tagged azstack-project=wlagent.
#   cae-wlagent-stg       no VNet integration (cannot be added later) -> Terraform re-creates it
#   vnet-wlagent-ix-stg   indexer-only /24 VNet; the NAT gateway must move to the stack VNet
#   role assignments of id-wlagent-stg -> Terraform re-creates them
set -euo pipefail
RG=$1
P=wlagent

tagged() {
  [ "$(az resource show --ids "$1" --query "tags.\"azstack-project\"" -o tsv 2>/dev/null)" = "$P" ]
}

VNET=$(az network vnet show -g "$RG" -n "vnet-$P-ix-stg" --query id -o tsv 2>/dev/null || true)
if [ -z "$VNET" ]; then
  echo "legacy-cleanup: nothing to do"
  exit 0
fi
tagged "$VNET" || { echo "vnet-$P-ix-stg is not tagged $P; refusing"; exit 1; }

# Storage service-endpoint rules point at the old subnet; drop them first.
ST=st${P}stg7311
for sn in $(az storage account network-rule list -g "$RG" -n "$ST" --query "virtualNetworkRules[].virtualNetworkResourceId" -o tsv 2>/dev/null); do
  az storage account network-rule remove -g "$RG" -n "$ST" --subnet "$sn" -o none
done

CAE=$(az containerapp env show -g "$RG" -n "cae-$P-stg" --query "{id:id,v:properties.vnetConfiguration.infrastructureSubnetId}" -o tsv 2>/dev/null || true)
read -r CAE_ID CAE_SUBNET <<<"$CAE" || true
if [ -n "${CAE_ID:-}" ] && [ -z "${CAE_SUBNET:-}" ] && tagged "$CAE_ID"; then
  echo "deleting $CAE_ID (no VNet integration)"
  az containerapp env delete --ids "$CAE_ID" --yes -o none
fi

echo "deleting $VNET"
az network vnet delete --ids "$VNET" -o none

PID=$(az identity show -g "$RG" -n "id-$P-stg" --query principalId -o tsv)
for id in $(az role assignment list --assignee "$PID" --all --query "[].id" -o tsv); do
  echo "deleting role assignment $id"
  az role assignment delete --ids "$id" -o none
done
