output "web_url" {
  value = "https://${azurerm_container_app.svc["web"].ingress[0].fqdn}"
}

output "langfuse_url" {
  value = local.langfuse_url
}

output "names" {
  description = "Read by the workflow."
  value = {
    acr          = azurerm_container_registry.acr.name
    web          = azurerm_container_app.svc["web"].name
    embed        = azurerm_container_app.svc["embed"].name
    lf           = azurerm_container_app.svc["lf"].name
    ops_job      = azurerm_container_app_job.ops.name
    function_app = azurerm_function_app_flex_consumption.ix.name
    storage      = azurerm_storage_account.ix.name
    nat_ip       = azurerm_public_ip.nat.ip_address
  }
}

output "redirect_uris" {
  description = "Add to the Entra app registration (infra/bootstrap.sh redirect)."
  value       = [for k in ["web", "lf"] : "https://${azurerm_container_app.svc[k].ingress[0].fqdn}/.auth/login/aad/callback"]
}
