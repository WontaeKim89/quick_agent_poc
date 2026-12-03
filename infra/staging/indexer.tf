# Durable Functions indexer on Flex Consumption, VNet-integrated (reaches Storage/Search via PE).
# Inbound: only the NAT IP (ops job) is allowed; the workflow adds the runner IP while deploying code.

resource "azurerm_service_plan" "ix" {
  name                = "asp-${local.p}-ix-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  os_type             = "Linux"
  sku_name            = "FC1"
  tags                = local.tags
}

resource "azurerm_function_app_flex_consumption" "ix" {
  name                              = "func-${local.p}-ix-${local.e}-${local.sfx}"
  resource_group_name               = local.rg
  location                          = local.loc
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

  app_settings = merge(local.otel_env, {
    AzureWebJobsStorage__accountName = azurerm_storage_account.ix.name
    AzureWebJobsStorage__credential  = "managedidentity"
    AzureWebJobsStorage__clientId    = azurerm_user_assigned_identity.app.client_id
    AZURE_CLIENT_ID                  = azurerm_user_assigned_identity.app.client_id
    STORAGE_ACCOUNT_URL              = azurerm_storage_account.ix.primary_blob_endpoint
    DOCS_CONTAINER                   = "docs"
    WORK_CONTAINER                   = "work"
    APP_ENV                          = "staging"
    AGENT                            = "domains/insurance-example"
    KNOWLEDGE_STORE                  = local.knowledge_env
    AZURE_SEARCH_ENDPOINT            = local.search_endpoint
    # embed has external ingress restricted to the NAT IP; the function egresses through that NAT.
    EMBEDDING_BASE_URL = "https://${azurerm_container_app.svc["embed"].ingress[0].fqdn}/v1"
    # 28 docs fan out at once against a CPU embedding app that starts from zero
    EMBEDDING_TIMEOUT = "180"
    EMBEDDING_BATCH   = "16"
  })

  site_config {
    # here, not in app_settings: the provider mirrors it and would show a diff on every plan
    application_insights_connection_string = azurerm_application_insights.appi.connection_string
    ip_restriction_default_action          = "Deny"
    scm_ip_restriction_default_action      = "Deny"
    ip_restriction {
      name       = "nat"
      ip_address = "${azurerm_public_ip.nat.ip_address}/32"
      action     = "Allow"
      priority   = 100
    }
  }

  # The provider writes AzureWebJobsStorage as a connection string with an empty AccountKey (shared
  # key is off), again on every update. It shadows the identity settings above and the host fails;
  # the workflow removes it after every apply, and it is ignored here so plans stay clean.
  lifecycle {
    ignore_changes = [app_settings["AzureWebJobsStorage"], app_settings["INDEXER_SRC"]] # INDEXER_SRC: deployed code version, set by the workflow
  }

  depends_on = [azurerm_role_assignment.ix_storage, azurerm_private_endpoint.pe, azurerm_subnet_nat_gateway_association.nat]
}
