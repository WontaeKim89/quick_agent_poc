# One VNet. Only the two Entra-protected UIs are public; data, AI and Langfuse stay inside.
#
#   snet-aca  /23  Container Apps env (web, embed, Langfuse proxy, ops job)   NAT egress
#   snet-pe   /24  private endpoints: Foundry, AI Search, Storage blob/queue/table
#   snet-pg   /24  Postgres Flexible (delegated)
#   snet-vm   /24  Langfuse VM (no public IP)                                  NAT egress
#   snet-func /24  Flex Consumption indexer (VNet integration)                  NAT egress

locals {
  cidr = "10.60.0.0/16"
  snet = {
    aca  = "10.60.0.0/23"
    pe   = "10.60.2.0/24"
    pg   = "10.60.3.0/24"
    vm   = "10.60.4.0/24"
    func = "10.60.5.0/24"
  }
  langfuse_ip = "10.60.4.10"
}

resource "azurerm_virtual_network" "vnet" {
  name                = "vnet-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  address_space       = [local.cidr]
  tags                = local.tags
}

resource "azurerm_subnet" "aca" {
  name                 = "snet-aca"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [local.snet.aca]

  delegation {
    name = "aca"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "pe" {
  name                 = "snet-pe"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [local.snet.pe]
}

resource "azurerm_subnet" "pg" {
  name                 = "snet-pg"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [local.snet.pg]

  delegation {
    name = "pg"
    service_delegation {
      name    = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "vm" {
  name                 = "snet-vm"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [local.snet.vm]
}

resource "azurerm_subnet" "func" {
  name                 = "snet-func"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.vnet.name
  address_prefixes     = [local.snet.func]

  delegation {
    name = "flex"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

# Langfuse VM: only the VNet may reach port 3000 (the proxy app). No SSH rule; admin is via run-command.
resource "azurerm_network_security_group" "vm" {
  name                = "nsg-${local.p}-vm-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  tags                = local.tags

  security_rule {
    name                       = "allow-langfuse-from-vnet"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_address_prefix      = "VirtualNetwork"
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "3000"
  }
  security_rule {
    name                       = "deny-other-inbound"
    priority                   = 4000
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_address_prefix      = "*"
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "*"
  }
}

resource "azurerm_subnet_network_security_group_association" "vm" {
  subnet_id                 = azurerm_subnet.vm.id
  network_security_group_id = azurerm_network_security_group.vm.id
}

# ── NAT (existing ng/pip): fixed egress IP for apps, VM and indexer ─────────────
resource "azurerm_public_ip" "nat" {
  name                = "pip-${local.p}-nat-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}

resource "azurerm_nat_gateway" "nat" {
  name                = "ng-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  sku_name            = "Standard"
  tags                = local.tags
}

resource "azurerm_nat_gateway_public_ip_association" "nat" {
  nat_gateway_id       = azurerm_nat_gateway.nat.id
  public_ip_address_id = azurerm_public_ip.nat.id
}

resource "azurerm_subnet_nat_gateway_association" "nat" {
  for_each = {
    aca  = azurerm_subnet.aca.id
    vm   = azurerm_subnet.vm.id
    func = azurerm_subnet.func.id
  }
  subnet_id      = each.value
  nat_gateway_id = azurerm_nat_gateway.nat.id
}

# ── Private DNS ────────────────────────────────────────────────────────────────
# privatelink.blob.core.windows.net already exists in this resource group (another project).
# Zone names are unique per RG, so we link our VNet to it and let our PE add its own A record;
# the zone itself is not modified. Everything else is ours.
locals {
  zones_new = toset(concat(
    [
      "privatelink.openai.azure.com",
      "privatelink.cognitiveservices.azure.com",
      "privatelink.services.ai.azure.com",
      "privatelink.queue.core.windows.net",
      "privatelink.table.core.windows.net",
    ],
    local.search_on ? ["privatelink.search.windows.net"] : [],
  ))
  zone_blob = "privatelink.blob.core.windows.net"
  zone_id = merge(
    { for z in local.zones_new : z => azurerm_private_dns_zone.z[z].id },
    { (local.zone_blob) = data.azurerm_private_dns_zone.blob.id },
  )
}

resource "azurerm_private_dns_zone" "z" {
  for_each            = local.zones_new
  name                = each.key
  resource_group_name = local.rg
  tags                = local.tags
}

data "azurerm_private_dns_zone" "blob" {
  name                = local.zone_blob
  resource_group_name = local.rg
}

resource "azurerm_private_dns_zone_virtual_network_link" "z" {
  for_each              = toset(concat(tolist(local.zones_new), [local.zone_blob]))
  name                  = "link-${local.p}-${local.e}"
  resource_group_name   = local.rg
  private_dns_zone_name = each.key
  virtual_network_id    = azurerm_virtual_network.vnet.id
  tags                  = local.tags
  depends_on            = [azurerm_private_dns_zone.z]
}

locals {
  pe_targets = merge(
    {
      ai = {
        id    = azurerm_cognitive_account.ai.id
        sub   = "account"
        zones = ["privatelink.openai.azure.com", "privatelink.cognitiveservices.azure.com", "privatelink.services.ai.azure.com"]
      }
      blob  = { id = azurerm_storage_account.ix.id, sub = "blob", zones = [local.zone_blob] }
      queue = { id = azurerm_storage_account.ix.id, sub = "queue", zones = ["privatelink.queue.core.windows.net"] }
      table = { id = azurerm_storage_account.ix.id, sub = "table", zones = ["privatelink.table.core.windows.net"] }
    },
    local.search_on ? {
      search = { id = azurerm_search_service.search[0].id, sub = "searchService", zones = ["privatelink.search.windows.net"] }
    } : {},
  )
}

resource "azurerm_private_endpoint" "pe" {
  for_each            = local.pe_targets
  name                = "pe-${local.p}-${each.key}-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  subnet_id           = azurerm_subnet.pe.id
  tags                = local.tags

  private_service_connection {
    name                           = "psc-${each.key}"
    private_connection_resource_id = each.value.id
    subresource_names              = [each.value.sub]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [for z in each.value.zones : local.zone_id[z]]
  }
}
