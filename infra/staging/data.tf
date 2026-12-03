# App Postgres (checkpointer/store; pgvector when knowledge_store=pgvector) and the indexer Storage.
# Postgres: public access off, reached through a private endpoint in snet-pe.

resource "random_password" "pg" {
  length  = 32
  special = false
}

resource "azurerm_postgresql_flexible_server" "pg" {
  name                = "psql-${local.p}-${var.pg_location}-${local.sfx}" # failed koreacentral attempt still reserves the old name
  resource_group_name = local.rg
  # koreacentral had no Burstable capacity on 2026-12-03 (SkuNotAvailable for B1ms/B2s in every zone),
  # so the server lives in pg_location and the VNet reaches it through a private endpoint.
  location                      = var.pg_location
  version                       = "16"
  sku_name                      = var.pg_sku
  storage_mb                    = 32768
  backup_retention_days         = 7
  administrator_login           = "azadmin"
  administrator_password        = random_password.pg.result
  public_network_access_enabled = false
  tags                          = local.tags

  lifecycle {
    ignore_changes = [zone, high_availability]
  }
}

resource "azurerm_postgresql_flexible_server_configuration" "ext" {
  name      = "azure.extensions"
  server_id = azurerm_postgresql_flexible_server.pg.id
  value     = "VECTOR"
}

resource "azurerm_postgresql_flexible_server_database" "app" {
  name      = local.p
  server_id = azurerm_postgresql_flexible_server.pg.id
  charset   = "UTF8"
  collation = "en_US.utf8"
  # one operation at a time on the server ("busy processing another operation")
  depends_on = [azurerm_postgresql_flexible_server_configuration.ext]
}

locals {
  pg_url = format("postgresql://azadmin:%s@%s:5432/%s?sslmode=require",
  random_password.pg.result, azurerm_postgresql_flexible_server.pg.fqdn, local.p)
}

# Indexer storage (Durable task hub + deploy package + source docs + stage outputs).
# Private endpoints only, Entra auth only. Uploading source docs: infra/upload-docs.sh.
resource "azurerm_storage_account" "ix" {
  name                            = "st${local.p}stg${local.sfx}"
  resource_group_name             = local.rg
  location                        = local.loc
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  public_network_access_enabled   = false
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  tags                            = local.tags

  # Explicit so the old IP / service-endpoint rules are dropped.
  network_rules {
    default_action = "Deny"
    bypass         = ["AzureServices"]
  }
}

resource "azurerm_storage_container" "ix" {
  for_each              = toset(["deploy", "docs", "work"])
  name                  = each.key
  storage_account_id    = azurerm_storage_account.ix.id
  container_access_type = "private"
}

resource "azurerm_role_assignment" "ix_storage" {
  for_each             = toset(["Storage Blob Data Owner", "Storage Queue Data Contributor", "Storage Table Data Contributor"])
  scope                = azurerm_storage_account.ix.id
  role_definition_name = each.key
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}
