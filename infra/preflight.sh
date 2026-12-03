#!/usr/bin/env bash
# Checks the things that failed apply in the past: region/SKU availability, model quota,
# policy-allowed VM sizes and regions, reserved names. Read-only.
#   infra/preflight.sh <resource-group>
# Workflow variables come from the environment (AI_LOCATION=... CHAT_SKU=...), else `gh`, else the
# Terraform defaults. A check the current identity cannot read is SKIP, not FAIL: the CI identity
# (RG scope) runs it before every apply; run it with the owner account before pushing for the
# subscription-level checks. Exit 1 when any check fails.
set -uo pipefail
RG=$1
REPO=WontaeKim89/quick_agent_poc
TF=$(cd "$(dirname "$0")" && pwd)/staging
SUB=$(az account show --query id -o tsv)
RG_ID=$(az group show -n "$RG" --query id -o tsv)

var() { # env var, else GitHub variable, else Terraform default
  local v=${!1:-}
  [ -z "$v" ] && v=$(gh api "repos/$REPO/actions/variables/$1" --jq .value 2>/dev/null || true)
  [[ $v == \{* ]] && v="" # API error body (e.g. GitHub blocked on this network)
  if [ -z "$v" ]; then
    v=$(awk -v n="\"$2\"" '$0 ~ "variable "n {f=1} f && /default/ {gsub(/[" ]/,"",$3); print $3; exit}' "$TF"/*.tf)
  fi
  echo "$v"
}

LOC=koreacentral
AI_LOC=$(var AI_LOCATION ai_location)
CHAT_SKU=$(var CHAT_SKU chat_sku)
CHAT_CAP=$(var CHAT_CAPACITY chat_capacity)
CHAT_ON=$(var CHAT_DEPLOYMENT chat_deployment)
PG_LOC=$(var PG_LOCATION pg_location)
PG_SKU=$(var PG_SKU pg_sku)
VM_SIZE=$(grep -oE 'Standard_[A-Za-z0-9_]+' "$TF/langfuse.tf" | head -1)
MODEL=gpt-6-sol
MODEL_VER=$(grep -oE 'version = "[0-9-]+"' "$TF/ai.tf" | head -1 | cut -d'"' -f2)
AI_NAME=$([ "$AI_LOC" = "$LOC" ] && echo "aif-wlagent-stg-7311" || echo "aif-wlagent-${AI_LOC//-/}-7311")
PG_NAME="psql-wlagent-$PG_LOC-7311"

ROWS=()
FAIL=0
row() {
  ROWS+=("$1|$2|$3")
  if [ "$2" = FAIL ]; then FAIL=1; fi
  return 0
}

# 1. VM size against custom policy "allowed sizes" rules (notIn lists); one call, parsed locally
if DEFS=$(az policy definition list --query "[?policyType=='Custom'].policyRule" -o json 2>/dev/null); then
  ALLOWED=$(echo "$DEFS" | python3 -c '
import json, sys
def walk(x):
    if isinstance(x, dict):
        if str(x.get("field", "")).endswith("virtualMachines/sku.name") and "notIn" in x:
            print(" ".join(x["notIn"]))
        for v in x.values(): walk(v)
    elif isinstance(x, list):
        for v in x: walk(v)
walk(json.load(sys.stdin))')
  if [ -z "$ALLOWED" ] || echo " $ALLOWED " | grep -q " $VM_SIZE "; then
    row "VM size $VM_SIZE (policy)" PASS "${ALLOWED:+in allow-list}"
  else
    row "VM size $VM_SIZE (policy)" FAIL "not in allow-list: $ALLOWED"
  fi
else
  row "VM size $VM_SIZE (policy)" SKIP "cannot read policy definitions"
fi

# 2. VM size offered in the region for this subscription
if R=$(az vm list-skus -l "$LOC" --size "$VM_SIZE" --query "[0].restrictions[].reasonCode" -o tsv 2>/dev/null); then
  [ -z "$R" ] && row "VM $VM_SIZE in $LOC" PASS "" || row "VM $VM_SIZE in $LOC" FAIL "restricted: $R"
else
  row "VM $VM_SIZE in $LOC" SKIP "cannot list SKUs"
fi

# 3. Postgres SKU in its region
if J=$(az postgres flexible-server list-skus -l "$PG_LOC" -o json 2>/dev/null); then
  R=$(echo "$J" | python3 -c "
import json, sys
d = json.load(sys.stdin)[0]
skus = {s['name']: s for e in d.get('supportedServerEditions', []) for s in e['supportedServerSkus']}
s = skus.get('${PG_SKU#B_}')
print('not offered' if not s else ','.join(r.get('reasonCode', '') for r in s.get('restrictions') or []))")
  [ -z "$R" ] && row "Postgres $PG_SKU in $PG_LOC" PASS "listed (capacity can still fail at create)" \
    || row "Postgres $PG_SKU in $PG_LOC" FAIL "$R"
else
  row "Postgres $PG_SKU in $PG_LOC" SKIP "cannot list SKUs"
fi

# 4. Model capacity for the deployment type and region (or already deployed)
EXISTING=$(az cognitiveservices account deployment show -g "$RG" -n "$AI_NAME" --deployment-name "$MODEL" --query sku.capacity -o tsv 2>/dev/null)
if [ "$CHAT_ON" = false ]; then
  row "$MODEL $CHAT_SKU in $AI_LOC" PASS "deployment disabled (CHAT_DEPLOYMENT=false)"
elif [ -n "$EXISTING" ]; then
  row "$MODEL $CHAT_SKU in $AI_LOC" PASS "already deployed ($EXISTING)"
elif CAP=$(az rest --method get --url "https://management.azure.com/subscriptions/$SUB/providers/Microsoft.CognitiveServices/modelCapacities?api-version=2024-10-01&modelFormat=OpenAI&modelName=$MODEL&modelVersion=$MODEL_VER" \
  --query "value[?location=='$AI_LOC' && properties.skuName=='$CHAT_SKU'].properties.availableCapacity | [0]" -o tsv 2>/dev/null); then
  if [ -n "$CAP" ] && [ "$CAP" -ge "$CHAT_CAP" ]; then
    row "$MODEL $CHAT_SKU in $AI_LOC" PASS "available $CAP >= $CHAT_CAP"
  else
    row "$MODEL $CHAT_SKU in $AI_LOC" FAIL "available ${CAP:-0} < $CHAT_CAP"
  fi
else
  row "$MODEL $CHAT_SKU in $AI_LOC" SKIP "cannot read model capacity"
fi

# 5. Regions blocked by a region policy assigned to the RG
if NAMES=$(az policy assignment list --scope "$RG_ID" --disable-scope-strict-match --query "[].displayName" -o tsv 2>/dev/null); then
  for L in "$LOC" "$AI_LOC" "$PG_LOC"; do
    D=$(az account list-locations --query "[?name=='$L'].displayName | [0]" -o tsv 2>/dev/null)
    if [ -n "$D" ] && echo "$NAMES" | grep -qi "blocking $D region"; then
      row "region $L" FAIL "blocked by a region policy"
    else
      row "region $L" PASS ""
    fi
  done
else
  row "regions" SKIP "cannot read policy assignments"
fi

# 6. Names held by soft-deleted or failed resources
if DEL=$(az cognitiveservices account list-deleted --query "[?name=='$AI_NAME'].location" -o tsv 2>/dev/null); then
  [ -z "$DEL" ] && row "name $AI_NAME" PASS "" || row "name $AI_NAME" FAIL "soft-deleted in $DEL (purge or rename)"
else
  row "name $AI_NAME" SKIP "cannot list deleted accounts"
fi
OWN=$(az postgres flexible-server show -g "$RG" -n "$PG_NAME" --query location -o tsv 2>/dev/null)
if [ -n "$OWN" ]; then
  row "name $PG_NAME" PASS "exists (ours)"
elif AVAIL=$(az rest --method post --url "https://management.azure.com/subscriptions/$SUB/providers/Microsoft.DBforPostgreSQL/checkNameAvailability?api-version=2024-08-01" \
  --body "{\"name\":\"$PG_NAME\",\"type\":\"Microsoft.DBforPostgreSQL/flexibleServers\"}" --query nameAvailable -o tsv 2>/dev/null); then
  [ "$AVAIL" = true ] && row "name $PG_NAME" PASS "" || row "name $PG_NAME" FAIL "name not available"
else
  row "name $PG_NAME" SKIP "cannot check name"
fi

printf '%-44s %-5s %s\n' CHECK RESULT DETAIL
for r in "${ROWS[@]}"; do IFS='|' read -r a b c <<<"$r"; printf '%-44s %-5s %s\n' "$a" "$b" "$c"; done
[ $FAIL = 0 ] && echo "preflight: ok" || { echo "preflight: FAILED"; exit 1; }
