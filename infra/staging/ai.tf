# Foundry (gpt-6-sol) and AI Search. Both public-off behind private endpoints, called with the
# app identity (no keys).

resource "azurerm_cognitive_account" "ai" {
  name                          = "aif-${local.p}-${local.e}-${local.sfx}"
  resource_group_name           = local.rg
  location                      = local.loc
  kind                          = "AIServices"
  sku_name                      = "S0"
  custom_subdomain_name         = "aif-${local.p}-${local.e}-${local.sfx}"
  local_auth_enabled            = false
  public_network_access_enabled = false
  tags                          = local.tags

  network_acls {
    default_action = "Deny"
  }

  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_cognitive_deployment" "chat" {
  name                 = "gpt-6-sol"
  cognitive_account_id = azurerm_cognitive_account.ai.id

  model {
    format  = "OpenAI"
    name    = "gpt-6-sol"
    version = "2026-09-22" # az cognitiveservices model list -l koreacentral (2026-12-02)
  }

  sku {
    name     = "GlobalStandard"
    capacity = 50
  }
}

resource "azurerm_role_assignment" "ai" {
  scope                = azurerm_cognitive_account.ai.id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

# Basic: Free cannot restrict network access (subscription policy) and has no private endpoint.
resource "azurerm_search_service" "search" {
  count                         = local.search_on ? 1 : 0
  name                          = "srch-${local.p}-${local.e}-${local.sfx}"
  resource_group_name           = local.rg
  location                      = local.loc
  sku                           = "basic"
  public_network_access_enabled = false
  local_authentication_enabled  = false
  tags                          = local.tags
}

resource "azurerm_role_assignment" "search" {
  for_each             = local.search_on ? toset(["Search Index Data Contributor", "Search Service Contributor"]) : toset([])
  scope                = azurerm_search_service.search[0].id
  role_definition_name = each.key
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}
