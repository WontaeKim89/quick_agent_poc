# 데이터 — data.kind: postgres | cosmos | none

locals {
  pg_on     = local.data_kind == "postgres"
  cosmos_on = local.data_kind == "cosmos"
  pg_url = local.pg_on ? format(
    "postgresql://azadmin:%s@%s:5432/%s?sslmode=require",
    random_password.pg[0].result, azurerm_postgresql_flexible_server.pg[0].fqdn, local.p
  ) : ""
  cosmos_conn = local.cosmos_on ? azurerm_cosmosdb_account.cosmos[0].primary_sql_connection_string : ""
}

resource "random_password" "pg" {
  count   = local.pg_on ? 1 : 0
  length  = 32
  special = false
}

resource "azurerm_postgresql_flexible_server" "pg" {
  count                         = local.pg_on ? 1 : 0
  name                          = "psql-${local.p}-${local.e}-${local.sfx}"
  resource_group_name           = local.rg
  location                      = local.s.region
  version                       = "16"
  sku_name                      = local.size.pg_sku
  storage_mb                    = 32768
  backup_retention_days         = local.size.pg_backup
  administrator_login           = "azadmin"
  administrator_password        = random_password.pg[0].result
  public_network_access_enabled = !local.private
  delegated_subnet_id           = local.private ? azurerm_subnet.pg[0].id : null
  private_dns_zone_id           = local.private ? azurerm_private_dns_zone.pg[0].id : null
  tags                          = local.tags

  # GUARD : Azure 가 zone 을 자동 배정 → 다음 plan 에 가짜 변경. 무시한다.
  lifecycle {
    ignore_changes = [zone, high_availability]
  }
  depends_on = [azurerm_private_dns_zone_virtual_network_link.pg]
}

resource "azurerm_postgresql_flexible_server_configuration" "ext" {
  count     = local.pg_on && contains(try(local.s.data.extensions, []), "vector") ? 1 : 0
  name      = "azure.extensions"
  server_id = azurerm_postgresql_flexible_server.pg[0].id
  value     = "VECTOR"
}

resource "azurerm_postgresql_flexible_server_database" "app" {
  count     = local.pg_on ? 1 : 0
  name      = local.p
  server_id = azurerm_postgresql_flexible_server.pg[0].id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

# public 모드: Azure 내부 출발(0.0.0.0~0.0.0.0, Container Apps 출구 IP 가 고정이 아님) + 운영자 IP 만.
# 전체 개방(0.0.0.0~255.255.255.255)은 check_plan 이 막는다.
resource "azurerm_postgresql_flexible_server_firewall_rule" "azure" {
  count            = local.pg_on && !local.private ? 1 : 0
  name             = "allow-azure-internal"
  server_id        = azurerm_postgresql_flexible_server.pg[0].id
  start_ip_address = "0.0.0.0"
  end_ip_address   = "0.0.0.0"
}

resource "azurerm_postgresql_flexible_server_firewall_rule" "ops" {
  for_each         = local.pg_on && !local.private ? toset([for c in local.allow_ips : split("/", c)[0]]) : toset([])
  name             = "ops-${replace(each.key, ".", "-")}"
  server_id        = azurerm_postgresql_flexible_server.pg[0].id
  start_ip_address = each.key
  end_ip_address   = each.key
}

resource "azurerm_cosmosdb_account" "cosmos" {
  count                         = local.cosmos_on ? 1 : 0
  name                          = "cosmos-${local.p}-${local.e}-${local.sfx}"
  resource_group_name           = local.rg
  location                      = local.s.region
  offer_type                    = "Standard"
  kind                          = "GlobalDocumentDB"
  public_network_access_enabled = !local.private
  # 0.0.0.0 = Azure 내부 출발 허용
  ip_range_filter = local.private ? [] : concat(["0.0.0.0"], local.allow_ips)
  tags            = local.tags

  capabilities {
    name = "EnableServerless"
  }
  consistency_policy {
    consistency_level = "Session"
  }
  geo_location {
    location          = local.s.region
    failover_priority = 0
  }
}

resource "azurerm_cosmosdb_sql_database" "app" {
  count               = local.cosmos_on ? 1 : 0
  name                = local.p
  resource_group_name = local.rg
  account_name        = azurerm_cosmosdb_account.cosmos[0].name
}
