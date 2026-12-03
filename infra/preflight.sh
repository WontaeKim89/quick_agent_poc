#!/usr/bin/env bash
# Checks the things that failed apply in the past, before pushing an infra change:
# region/SKU availability, model quota, policy-allowed VM sizes and regions, reserved names.
# Read-only. Needs `az login` with access to the subscription (owner account). Workflow variables
# come from the environment (AI_LOCATION=... CHAT_SKU=...), else `gh`, else Terraform defaults.
# Exit 1 when any check fails.
#   infra/preflight.sh <resource-group>
set -uo pipefail
RG=$1
REPO=WontaeKim89/quick_agent_poc
TF=$(cd "$(dirname "$0")" && pwd)/staging
SUB=$(az account show --query id -o tsv)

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
ALLOWED=$(az policy definition list --query "[?policyType=='Custom'].policyRule" -o json 2>/dev/null | python3 -c '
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
  row "VM size $VM_SIZE" PASS "${ALLOWED:+in policy allow-list}"
else
  row "VM size $VM_SIZE" FAIL "not in policy allow-list: $ALLOWED"
fi

# 2. VM size offered in the region (no restriction for this subscription)
R=$(az vm list-skus -l "$LOC" --size "$VM_SIZE" --query "[0].restrictions[].reasonCode" -o tsv 2>/dev/null)
[ -z "$R" ] && row "VM $VM_SIZE in $LOC" PASS "" || row "VM $VM_SIZE in $LOC" FAIL "restricted: $R"

# 3. Postgres SKU in its region
R=$(az postgres flexible-server list-skus -l "$PG_LOC" -o json 2>/dev/null | python3 -c "
import json, sys
d = json.load(sys.stdin)[0]
skus = {s['name']: s for e in d.get('supportedServerEditions', []) for s in e['supportedServerSkus']}
s = skus.get('${PG_SKU#B_}')
print('missing' if not s else ','.join(r.get('reasonCode', '') for r in s.get('restrictions') or []))" 2>/dev/null)
[ -z "$R" ] && row "Postgres $PG_SKU in $PG_LOC" PASS "listed, no restriction (capacity can still fail at create)" \
  || row "Postgres $PG_SKU in $PG_LOC" FAIL "$R"

# 4. Model capacity for the deployment type and region
if [ "$CHAT_ON" = false ]; then
  row "$MODEL $CHAT_SKU in $AI_LOC" PASS "deployment disabled (CHAT_DEPLOYMENT=false)"
else
  CAP=$(az rest --method get --url "https://management.azure.com/subscriptions/$SUB/providers/Microsoft.CognitiveServices/modelCapacities?api-version=2024-10-01&modelFormat=OpenAI&modelName=$MODEL&modelVersion=$MODEL_VER" \
    --query "value[?location=='$AI_LOC' && properties.skuName=='$CHAT_SKU'].properties.availableCapacity | [0]" -o tsv 2>/dev/null)
  if [ -n "$CAP" ] && [ "$CAP" -ge "$CHAT_CAP" ]; then
    row "$MODEL $CHAT_SKU in $AI_LOC" PASS "available $CAP >= $CHAT_CAP"
  else
    EXISTING=$(az cognitiveservices account deployment show -g "$RG" -n "$AI_NAME" --deployment-name "$MODEL" --query sku.capacity -o tsv 2>/dev/null)
    [ -n "$EXISTING" ] && row "$MODEL $CHAT_SKU in $AI_LOC" PASS "already deployed ($EXISTING)" \
      || row "$MODEL $CHAT_SKU in $AI_LOC" FAIL "available ${CAP:-0} < $CHAT_CAP"
  fi
fi

# 5. Regions denied by policy (location rules with notIn / in lists)
for L in "$LOC" "$AI_LOC" "$PG_LOC"; do
  if az policy assignment list --scope "$(az group show -n "$RG" --query id -o tsv)" --disable-scope-strict-match \
    --query "[].displayName" -o tsv | grep -qi "blocking $(az account list-locations --query "[?name=='$L'].displayName | [0]" -o tsv) region"; then
    row "region $L" FAIL "blocked by a region policy"
  else
    row "region $L" PASS ""
  fi
done

# 6. Names held by soft-deleted or failed resources
DEL=$(az cognitiveservices account list-deleted --query "[?name=='$AI_NAME'].location" -o tsv 2>/dev/null)
[ -z "$DEL" ] && row "name $AI_NAME" PASS "" || row "name $AI_NAME" FAIL "soft-deleted in $DEL (purge or rename)"
OWN=$(az postgres flexible-server show -g "$RG" -n "$PG_NAME" --query location -o tsv 2>/dev/null)
AVAIL=$(az rest --method post --url "https://management.azure.com/subscriptions/$SUB/providers/Microsoft.DBforPostgreSQL/checkNameAvailability?api-version=2024-08-01" \
  --body "{\"name\":\"$PG_NAME\",\"type\":\"Microsoft.DBforPostgreSQL/flexibleServers\"}" --query nameAvailable -o tsv 2>/dev/null)
if [ -n "$OWN" ] || [ "$AVAIL" = true ]; then row "name $PG_NAME" PASS "${OWN:+exists (ours)}"; else row "name $PG_NAME" FAIL "name not available"; fi

printf '%-40s %-5s %s\n' CHECK RESULT DETAIL
for r in "${ROWS[@]}"; do IFS='|' read -r a b c <<<"$r"; printf '%-40s %-5s %s\n' "$a" "$b" "$c"; done
[ $FAIL = 0 ] && echo "preflight: ok" || { echo "preflight: FAILED (do not push)"; exit 1; }
