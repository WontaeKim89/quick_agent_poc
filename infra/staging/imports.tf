# Resources created by the first (azstack) attempt, adopted into this state.
# Import blocks are no-ops once the resource is in state. Delete this file after the first
# successful apply (otherwise a fresh environment after `destroy` would fail to import).
#
# Not adopted (removed by infra/legacy-cleanup.sh before the first apply):
#   cae-wlagent-stg      built without VNet integration, which cannot be added later
#   vnet-wlagent-ix-stg  /24 indexer-only VNet; replaced by the single stack VNet
#   role assignments of id-wlagent-stg (re-created here; their ids are random GUIDs)

locals {
  arm = "${local.rg_id}/providers"
}

import {
  to = azurerm_container_registry.acr
  id = "${local.arm}/Microsoft.ContainerRegistry/registries/${local.acr_name}"
}

import {
  to = azurerm_user_assigned_identity.app
  id = "${local.arm}/Microsoft.ManagedIdentity/userAssignedIdentities/id-${local.p}-${local.e}"
}

import {
  to = azurerm_log_analytics_workspace.law
  id = "${local.arm}/Microsoft.OperationalInsights/workspaces/log-${local.p}-${local.e}"
}

import {
  to = azurerm_application_insights.appi
  id = "${local.arm}/Microsoft.Insights/components/appi-${local.p}-${local.e}"
}

import {
  to = azurerm_nat_gateway.nat
  id = "${local.arm}/Microsoft.Network/natGateways/ng-${local.p}-${local.e}"
}

import {
  to = azurerm_public_ip.nat
  id = "${local.arm}/Microsoft.Network/publicIPAddresses/pip-${local.p}-nat-${local.e}"
}

import {
  to = azurerm_nat_gateway_public_ip_association.nat
  id = "${local.arm}/Microsoft.Network/natGateways/ng-${local.p}-${local.e}|${local.arm}/Microsoft.Network/publicIPAddresses/pip-${local.p}-nat-${local.e}"
}

import {
  to = azurerm_storage_account.ix
  id = "${local.arm}/Microsoft.Storage/storageAccounts/st${local.p}stg${local.sfx}"
}

import {
  for_each = toset(["deploy", "docs", "work"])
  to       = azurerm_storage_container.ix[each.key]
  id       = "${local.arm}/Microsoft.Storage/storageAccounts/st${local.p}stg${local.sfx}/blobServices/default/containers/${each.key}"
}

import {
  to = azurerm_service_plan.ix
  id = "${local.arm}/Microsoft.Web/serverFarms/asp-${local.p}-ix-${local.e}"
}
