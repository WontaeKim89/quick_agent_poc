#!/usr/bin/env bash
# One-time setup the workflow cannot do for itself. Run by the resource group owner (az login).
#
#   infra/bootstrap.sh init <resource-group> <github-owner/repo>
#       tfstate Storage (Entra auth only, no shared key, deny by default)
#       CI identity id-wlagent-github + federated credential (environment staging only)
#       roles: RG Contributor, RBAC Administrator limited to the app roles, tfstate blob data
#       Entra app registration for Container Apps built-in auth (+ client secret)
#       GitHub secrets/variables for the workflow
#   infra/bootstrap.sh redirect <url> [<url> ...]
#       add Easy Auth redirect URIs (the workflow prints them after the first apply)
set -euo pipefail

P=wlagent
TAG="azstack-project=$P"
APP_NAME="$P-staging-auth"

init() {
  local rg=$1 repo=$2
  local loc sub tenant st ci_id ci_pid
  loc=$(az group show -n "$rg" --query location -o tsv)
  sub=$(az account show --query id -o tsv)
  tenant=$(az account show --query tenantId -o tsv)

  # tfstate storage: name is stored as a GitHub variable, so a random suffix is fine.
  st=$(az storage account list -g "$rg" --query "[?tags.\"azstack-project\"=='$P' && starts_with(name,'st${P}tf')].name | [0]" -o tsv)
  if [ -z "$st" ]; then
    st="st${P}tf$(LC_ALL=C tr -dc a-z0-9 </dev/urandom | head -c 6)"
    az storage account create -g "$rg" -n "$st" -l "$loc" --sku Standard_LRS --kind StorageV2 \
      --min-tls-version TLS1_2 --allow-blob-public-access false --allow-shared-key-access false \
      --public-network-access Enabled --default-action Deny --tags "$TAG" azstack-env=shared -o none
    az storage account blob-service-properties update -g "$rg" -n "$st" --enable-versioning true -o none
  fi
  az storage container-rm create -g "$rg" --storage-account "$st" -n tfstate -o none 2>/dev/null || true

  # CI identity (no app registration needed for GitHub OIDC).
  az identity create -g "$rg" -n "id-$P-github" -l "$loc" --tags "$TAG" azstack-env=shared -o none
  ci_id=$(az identity show -g "$rg" -n "id-$P-github" --query clientId -o tsv)
  ci_pid=$(az identity show -g "$rg" -n "id-$P-github" --query principalId -o tsv)
  az identity federated-credential create -g "$rg" --identity-name "id-$P-github" -n gh-staging \
    --issuer https://token.actions.githubusercontent.com --audiences api://AzureADTokenExchange \
    --subject "repo:$repo:environment:staging" -o none 2>/dev/null || true

  local rg_id st_id
  rg_id=$(az group show -n "$rg" --query id -o tsv)
  st_id=$(az storage account show -g "$rg" -n "$st" --query id -o tsv)
  assign "$ci_pid" Contributor "$rg_id"
  assign "$ci_pid" "Storage Blob Data Contributor" "$st_id"

  # Terraform grants the app identity these roles; the CI identity may grant/remove only these.
  local ids="" r
  for r in AcrPull "Cognitive Services OpenAI User" "Search Index Data Contributor" "Search Service Contributor" \
    "Storage Blob Data Owner" "Storage Queue Data Contributor" "Storage Table Data Contributor"; do
    ids+="${ids:+, }$(az role definition list --name "$r" --query '[0].name' -o tsv)"
  done
  local cond="((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {$ids})) AND ((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR (@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals {$ids}))"
  az role assignment create --assignee-object-id "$ci_pid" --assignee-principal-type ServicePrincipal \
    --role "Role Based Access Control Administrator" --scope "$rg_id" \
    --condition "$cond" --condition-version 2.0 -o none

  # Entra app for Easy Auth (web + Langfuse proxy).
  local app_id secret
  app_id=$(az ad app list --display-name "$APP_NAME" --query '[0].appId' -o tsv)
  if [ -z "$app_id" ]; then
    app_id=$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg \
      --enable-id-token-issuance true --query appId -o tsv)
    az ad sp create --id "$app_id" -o none
  fi
  secret=$(az ad app credential reset --id "$app_id" --append --display-name github --years 1 --query password -o tsv)

  gh secret set AZURE_CLIENT_ID -R "$repo" -b "$ci_id"
  gh secret set AZURE_TENANT_ID -R "$repo" -b "$tenant"
  gh secret set AZURE_SUBSCRIPTION_ID -R "$repo" -b "$sub"
  gh secret set ENTRA_CLIENT_SECRET -R "$repo" -b "$secret"
  gh variable set ENTRA_CLIENT_ID -R "$repo" -b "$app_id"
  gh variable set AZURE_RG -R "$repo" -b "$rg"
  gh variable set TFSTATE_ACCOUNT -R "$repo" -b "$st"
  gh variable set DEPLOY_ENABLED -R "$repo" -b true
  echo "bootstrap done: tfstate=$st ci=id-$P-github app=$APP_NAME"
}

assign() {
  az role assignment create --assignee-object-id "$1" --assignee-principal-type ServicePrincipal \
    --role "$2" --scope "$3" -o none
}

redirect() {
  local app_id
  app_id=$(az ad app list --display-name "$APP_NAME" --query '[0].appId' -o tsv)
  az ad app update --id "$app_id" --web-redirect-uris "$@"
  echo "redirect URIs set: $*"
}

cmd=${1:-}; shift || true
case "$cmd" in
  init) init "$@" ;;
  redirect) redirect "$@" ;;
  *) sed -n '2,13p' "$0"; exit 1 ;;
esac
