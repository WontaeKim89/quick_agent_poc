# 네트워크 — network.exposure × network.mode 로 결정된다.
#
#   exposure  앱 ingress              데이터·KV·AI·(ACR)          CAE
#   saas      인터넷 공개(access.mode)  mode=public: 퍼블릭+IP/RBAC  VNet 없음
#                                       mode=private: PE            VNet 통합
#   hybrid    인터넷 공개(외부 서비스)   PE 강제                     VNet 통합
#   closed    VNet 사설 IP 만           PE 강제                     VNet 통합 + 내부 LB + 앱 FQDN private DNS
#
# 회사 랜딩존(hub-spoke)이면: network.peer_vnet_id 로 hub 와 peering, network.dns_zone_ids 로 중앙 Private DNS zone 재사용
# (중앙 zone 이 있는데 새로 만들면 이름 해석이 갈라져 PE 가 안 풀린다).

locals {
  vnet_cidr   = try(local.s.network.vnet_cidr, "10.60.0.0/16")
  vnet_prefix = tonumber(split("/", local.vnet_cidr)[1])
  big         = local.vnet_prefix <= 21
  # /16~/21: CAE /23 · PE /24 · PG /24   |   /22~/24(네트워크팀 배정 소형 대역): CAE /27 · PE /27 · PG /28
  snet = {
    cae = local.big ? cidrsubnet(local.vnet_cidr, 23 - local.vnet_prefix, 0) : cidrsubnet(local.vnet_cidr, 27 - local.vnet_prefix, 0)
    pe  = local.big ? cidrsubnet(local.vnet_cidr, 24 - local.vnet_prefix, 2) : cidrsubnet(local.vnet_cidr, 27 - local.vnet_prefix, 1)
    pg  = local.big ? cidrsubnet(local.vnet_cidr, 24 - local.vnet_prefix, 3) : cidrsubnet(local.vnet_cidr, 28 - local.vnet_prefix, 4)
  }

  peer_vnet_id = try(local.s.network.peer_vnet_id, "")
  nat          = try(local.s.network.egress, "default") == "nat"
  acr_private  = local.private && try(local.s.acr.private, false)
  # 중앙(hub) Private DNS zone: { "privatelink.vaultcore.azure.net" = "<zone resource id>", ... }
  dns_existing = try(local.s.network.dns_zone_ids, {})

  pe_targets = merge(
    { kv = { id = azurerm_key_vault.kv.id, sub = "vault", zones = ["privatelink.vaultcore.azure.net"] } },
    local.ai_on ? { ai = {
      id    = azurerm_cognitive_account.ai[0].id
      sub   = "account"
      zones = ["privatelink.openai.azure.com", "privatelink.cognitiveservices.azure.com", "privatelink.services.ai.azure.com"]
    } } : {},
    local.cosmos_on ? { cosmos = { id = azurerm_cosmosdb_account.cosmos[0].id, sub = "Sql", zones = ["privatelink.documents.azure.com"] } } : {},
    local.acr_private ? { acr = { id = data.azurerm_container_registry.acr.id, sub = "registry", zones = ["privatelink.azurecr.io"] } } : {},
  )
  pe_zone_names = local.private ? toset(flatten([for t in values(local.pe_targets) : t.zones])) : toset([])
  # 중앙 zone 이 주어진 것은 만들지 않는다
  pe_zones_new = toset([for z in local.pe_zone_names : z if !contains(keys(local.dns_existing), z)])
  pe_zone_id   = merge({ for z in local.pe_zones_new : z => azurerm_private_dns_zone.pe[z].id }, local.dns_existing)
}

resource "azurerm_virtual_network" "vnet" {
  count               = local.private ? 1 : 0
  name                = "vnet-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  address_space       = [local.vnet_cidr]
  tags                = local.tags
}

resource "azurerm_subnet" "cae" {
  count                = local.private ? 1 : 0
  name                 = "snet-cae"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet[0].name
  address_prefixes     = [local.snet.cae]

  delegation {
    name = "aca"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "pe" {
  count                = local.private ? 1 : 0
  name                 = "snet-pe"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet[0].name
  address_prefixes     = [local.snet.pe]
}

resource "azurerm_subnet" "pg" {
  count                = local.private && local.pg_on ? 1 : 0
  name                 = "snet-pg"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet[0].name
  address_prefixes     = [local.snet.pg]

  delegation {
    name = "pg"
    service_delegation {
      name    = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

# ── 고정 출구 IP (외부 API 가 IP 화이트리스트를 요구할 때) ─────────────────────
resource "azurerm_public_ip" "nat" {
  count               = local.private && local.nat ? 1 : 0
  name                = "pip-${local.p}-nat-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}

resource "azurerm_nat_gateway" "nat" {
  count               = local.private && local.nat ? 1 : 0
  name                = "ng-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  sku_name            = "Standard"
  tags                = local.tags
}

resource "azurerm_nat_gateway_public_ip_association" "nat" {
  count                = local.private && local.nat ? 1 : 0
  nat_gateway_id       = azurerm_nat_gateway.nat[0].id
  public_ip_address_id = azurerm_public_ip.nat[0].id
}

resource "azurerm_subnet_nat_gateway_association" "cae" {
  count          = local.private && local.nat ? 1 : 0
  subnet_id      = azurerm_subnet.cae[0].id
  nat_gateway_id = azurerm_nat_gateway.nat[0].id
}

# ── hub peering (회사 랜딩존). spoke→hub 만 만든다. hub→spoke 는 hub 소유 팀이 만든다(보고서에 안내) ──
resource "azurerm_virtual_network_peering" "to_hub" {
  count                     = local.private && local.peer_vnet_id != "" ? 1 : 0
  name                      = "peer-${local.p}-${local.e}-to-hub"
  resource_group_name       = local.rg
  virtual_network_name      = azurerm_virtual_network.vnet[0].name
  remote_virtual_network_id = local.peer_vnet_id
  allow_forwarded_traffic   = true
  allow_gateway_transit     = false
  use_remote_gateways       = try(local.s.network.use_hub_gateway, false)
}

# ── PostgreSQL 위임 서브넷용 DNS (서버 전용 zone) ───────────────────────────────
resource "azurerm_private_dns_zone" "pg" {
  count               = local.private && local.pg_on ? 1 : 0
  name                = "${local.p}${local.e}.private.postgres.database.azure.com"
  resource_group_name = local.rg
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "pg" {
  count                 = local.private && local.pg_on ? 1 : 0
  name                  = "link-pg"
  resource_group_name   = local.rg
  private_dns_zone_name = azurerm_private_dns_zone.pg[0].name
  virtual_network_id    = azurerm_virtual_network.vnet[0].id
  tags                  = local.tags
}

# ── Private Endpoint (KV · AI · Cosmos · ACR) ──────────────────────────────────
resource "azurerm_private_dns_zone" "pe" {
  for_each            = local.pe_zones_new
  name                = each.key
  resource_group_name = local.rg
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "pe" {
  for_each              = local.pe_zones_new
  name                  = "link-${replace(each.key, ".", "-")}"
  resource_group_name   = local.rg
  private_dns_zone_name = azurerm_private_dns_zone.pe[each.key].name
  virtual_network_id    = azurerm_virtual_network.vnet[0].id
  tags                  = local.tags
}

resource "azurerm_private_endpoint" "pe" {
  for_each            = local.private ? local.pe_targets : {}
  name                = "pe-${local.p}-${each.key}-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  subnet_id           = azurerm_subnet.pe[0].id
  tags                = local.tags

  private_service_connection {
    name                           = "psc-${each.key}"
    private_connection_resource_id = each.value.id
    subresource_names              = [each.value.sub]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [for z in each.value.zones : local.pe_zone_id[z]]
  }
}

# ── 폐쇄망: 앱 FQDN(<app>.<env 기본 도메인>) → 내부 LB 사설 IP ─────────────────
resource "azurerm_private_dns_zone" "cae" {
  count               = local.closed ? 1 : 0
  name                = azurerm_container_app_environment.cae.default_domain
  resource_group_name = local.rg
  tags                = local.tags
}

resource "azurerm_private_dns_a_record" "cae" {
  for_each            = local.closed ? toset(["*", "@"]) : toset([])
  name                = each.key
  zone_name           = azurerm_private_dns_zone.cae[0].name
  resource_group_name = local.rg
  ttl                 = 300
  records             = [azurerm_container_app_environment.cae.static_ip_address]
  tags                = local.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "cae" {
  count                 = local.closed ? 1 : 0
  name                  = "link-cae"
  resource_group_name   = local.rg
  private_dns_zone_name = azurerm_private_dns_zone.cae[0].name
  virtual_network_id    = azurerm_virtual_network.vnet[0].id
  tags                  = local.tags
}
