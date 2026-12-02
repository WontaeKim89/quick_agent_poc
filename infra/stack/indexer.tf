# Repo-specific (not part of the azstack template): AI Search + Durable Functions indexer.
# render copies the template files over infra/stack/ but leaves this file alone.
#
# DECISION : Flex Consumption Function App in the stack VNet (network.exposure=hybrid, egress=nat).
# WHY      : subscription policy blocks public KV/PG and AI/Search without network rules. Flex reaches
#            its storage through a service endpoint; outbound shares the stack NAT IP, which the
#            embedding app (IP allowlist) and AI Search (ip rules) let in.
# LIMIT    : AI Search Free has no private endpoint, so it stays public with an IP allowlist.

locals {
  ix = try(local.s.indexer, null)
}

resource "azurerm_search_service" "search" {
  name                = local.s.search.name
  resource_group_name = local.rg
  location            = local.s.region
  sku                 = "free"
  # aadOrApiKey: the app and the indexer use Entra tokens (UAMI); keys stay for portal use.
  local_authentication_enabled = true
  authentication_failure_mode  = "http401WithBearerChallenge"
  allowed_ips                  = concat([for c in local.allow_ips : split("/", c)[0] if !startswith(c, "10.")], [azurerm_public_ip.nat[0].ip_address])
  tags                         = local.tags
}

resource "azurerm_role_assignment" "search" {
  for_each             = toset(["Search Index Data Contributor", "Search Service Contributor"])
  scope                = azurerm_search_service.search.id
  role_definition_name = each.key
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

resource "azurerm_subnet" "func" {
  name                 = "snet-func"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet[0].name
  address_prefixes     = [cidrsubnet(local.vnet_cidr, 24 - local.vnet_prefix, 4)]
  service_endpoints    = ["Microsoft.Storage"]

  delegation {
    name = "flex"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

# Same NAT as the Container Apps subnet: one fixed outbound IP for apps and indexer.
resource "azurerm_subnet_nat_gateway_association" "func" {
  subnet_id      = azurerm_subnet.func.id
  nat_gateway_id = azurerm_nat_gateway.nat[0].id
}

resource "azurerm_storage_account" "ix" {
  name                            = local.ix.storage
  resource_group_name             = local.rg
  location                        = local.s.region
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  tags                            = local.tags

  network_rules {
    default_action             = "Deny"
    bypass                     = ["AzureServices"]
    ip_rules                   = [for c in local.allow_ips : split("/", c)[0] if !startswith(c, "10.")]
    virtual_network_subnet_ids = [azurerm_subnet.func.id]
  }
}

resource "azurerm_storage_container" "ix" {
  for_each              = toset(["deploy", "docs", "work"])
  name                  = each.key
  storage_account_id    = azurerm_storage_account.ix.id
  container_access_type = "private"
}

# Durable Functions on identity-based storage needs blob + queue + table data roles.
resource "azurerm_role_assignment" "ix_storage" {
  for_each             = toset(["Storage Blob Data Owner", "Storage Queue Data Contributor", "Storage Table Data Contributor"])
  scope                = azurerm_storage_account.ix.id
  role_definition_name = each.key
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

# Operator uploads source documents to the docs container.
resource "azurerm_role_assignment" "ix_ops" {
  scope                = azurerm_storage_account.ix.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = data.azurerm_client_config.me.object_id
}

resource "azurerm_service_plan" "ix" {
  name                = "asp-${local.p}-ix-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  os_type             = "Linux"
  sku_name            = "FC1"
  tags                = local.tags
}

resource "azurerm_function_app_flex_consumption" "ix" {
  name                              = "func-${local.p}-ix-${local.e}-${local.sfx}"
  resource_group_name               = local.rg
  location                          = local.s.region
  service_plan_id                   = azurerm_service_plan.ix.id
  storage_container_type            = "blobContainer"
  storage_container_endpoint        = "${azurerm_storage_account.ix.primary_blob_endpoint}deploy"
  storage_authentication_type       = "UserAssignedIdentity"
  storage_user_assigned_identity_id = azurerm_user_assigned_identity.app.id
  runtime_name                      = "python"
  runtime_version                   = "3.13"
  maximum_instance_count            = 40
  instance_memory_in_mb             = 2048
  virtual_network_subnet_id         = azurerm_subnet.func.id
  tags                              = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  app_settings = {
    AzureWebJobsStorage__accountName      = azurerm_storage_account.ix.name
    AzureWebJobsStorage__credential       = "managedidentity"
    AzureWebJobsStorage__clientId         = azurerm_user_assigned_identity.app.client_id
    AZURE_CLIENT_ID                       = azurerm_user_assigned_identity.app.client_id
    STORAGE_ACCOUNT_URL                   = azurerm_storage_account.ix.primary_blob_endpoint
    DOCS_CONTAINER                        = "docs"
    WORK_CONTAINER                        = "work"
    APP_ENV                               = "staging"
    API_AUTH                              = "none"
    AGENT                                 = "domains/insurance-example"
    KNOWLEDGE_STORE                       = "azure_ai_search"
    AZURE_SEARCH_ENDPOINT                 = "https://${azurerm_search_service.search.name}.search.windows.net"
    EMBEDDING_BASE_URL                    = "https://${azurerm_container_app.svc["embed"].ingress[0].fqdn}/v1"
    APPLICATIONINSIGHTS_CONNECTION_STRING = azurerm_application_insights.appi.connection_string
  }

  site_config {
    dynamic "ip_restriction" {
      for_each = local.allow_ips
      content {
        name       = "allow-${ip_restriction.key}"
        ip_address = ip_restriction.value
        action     = "Allow"
        priority   = 100 + ip_restriction.key
      }
    }
  }

  depends_on = [azurerm_role_assignment.ix_storage, azurerm_storage_container.ix, azurerm_subnet_nat_gateway_association.func]
}

output "indexer" {
  value = {
    function_app = azurerm_function_app_flex_consumption.ix.name
    storage      = azurerm_storage_account.ix.name
    search       = "https://${azurerm_search_service.search.name}.search.windows.net"
    nat_ip       = azurerm_public_ip.nat[0].ip_address
  }
}

# Operator runs the golden set from a workstation against the same model and index.
resource "azurerm_role_assignment" "ops_ai" {
  scope                = azurerm_cognitive_account.ai[0].id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = data.azurerm_client_config.me.object_id
}

resource "azurerm_role_assignment" "ops_search" {
  scope                = azurerm_search_service.search.id
  role_definition_name = "Search Index Data Reader"
  principal_id         = data.azurerm_client_config.me.object_id
}
