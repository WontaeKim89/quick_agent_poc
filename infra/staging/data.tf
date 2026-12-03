# App Postgres (checkpointer/store; pgvector when knowledge_store=pgvector) and the indexer Storage.

resource "random_password" "pg" {
  length  = 32
  special = false
}

resource "azurerm_private_dns_zone" "pg" {
  name                = "${local.p}${local.e}.private.postgres.database.azure.com"
  resource_group_name = local.rg
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "pg" {
  name                  = "link-pg"
  resource_group_name   = local.rg
  private_dns_zone_name = azurerm_private_dns_zone.pg.name
  virtual_network_id    = azurerm_virtual_network.vnet.id
  tags                  = local.tags
}

resource "azurerm_postgresql_flexible_server" "pg" {
  name                          = "psql-${local.p}-${local.e}-${local.sfx}"
  resource_group_name           = local.rg
  location                      = local.loc
  version                       = "16"
  sku_name                      = var.pg_sku
  zone                          = var.pg_zone # unset zone hit SkuNotAvailable in koreacentral (2026-12-03)
  storage_mb                    = 32768
  backup_retention_days         = 7
  administrator_login           = "azadmin"
  administrator_password        = random_password.pg.result
  public_network_access_enabled = false
  delegated_subnet_id           = azurerm_subnet.pg.id
  private_dns_zone_id           = azurerm_private_dns_zone.pg.id
  tags                          = local.tags

  lifecycle {
    ignore_changes = [zone, high_availability]
  }
  depends_on = [azurerm_private_dns_zone_virtual_network_link.pg]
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
