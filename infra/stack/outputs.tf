output "resource_group" {
  value = local.rg
}

output "apps" {
  description = "서비스별 앱 이름·FQDN·노출 — up.sh/status.sh 가 읽는다"
  value = {
    for k, a in azurerm_container_app.svc : k => {
      name     = a.name
      fqdn     = a.ingress[0].fqdn
      external = a.ingress[0].external_enabled
      health   = try(local.services[k].health, "")
    }
  }
}

output "key_vault" {
  value = azurerm_key_vault.kv.name
}

output "ai" {
  value = local.ai_on ? {
    platform    = local.ai_platform
    account     = azurerm_cognitive_account.ai[0].name
    region      = local.ai_region
    endpoint    = azurerm_cognitive_account.ai[0].endpoint
    project     = local.ai_foundry ? azurerm_cognitive_account_project.proj[0].name : ""
    deployments = { for k, d in azurerm_cognitive_deployment.d : k => "${d.model[0].name}@${d.model[0].version} ${d.sku[0].name}/${d.sku[0].capacity}" }
  } : null
}

output "soft_delete_names" {
  description = "down.sh 가 destroy 후 purge 할 이름(정확 일치)"
  value = {
    key_vault = azurerm_key_vault.kv.name
    ai        = local.ai_on ? azurerm_cognitive_account.ai[0].name : ""
    ai_region = local.ai_region
  }
}

output "network" {
  value = {
    exposure     = local.exposure
    private      = local.private
    vnet         = local.private ? azurerm_virtual_network.vnet[0].name : ""
    subnets      = local.private ? local.snet : null
    cae_ip       = azurerm_container_app_environment.cae.static_ip_address
    cae_domain   = azurerm_container_app_environment.cae.default_domain
    nat_ip       = local.private && local.nat ? azurerm_public_ip.nat[0].ip_address : ""
    hub_peering  = local.peer_vnet_id
    private_eps  = local.private ? keys(local.pe_targets) : []
    shared_zones = keys(local.dns_existing)
  }
}
