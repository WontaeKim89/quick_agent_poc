# Staging stack: one VNet, everything private except the agent web UI and the Langfuse UI
# (both behind Entra sign-in). Runs from GitHub Actions (OIDC); see .github/workflows/deploy-staging.yml.
#
# No Key Vault: the runner sits on the internet and a private Key Vault would block its data-plane
# writes. Foundry, AI Search and Storage use the app identity (no keys). The remaining secrets
# (Postgres password, Langfuse keys, Entra client secret) live as Container App secrets and in
# the Langfuse VM's cloud-init. Move them to a private Key Vault when rotation/audit is needed.
terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.80" }
    azapi   = { source = "azure/azapi", version = "~> 2.0" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
  # Partial config: the workflow passes storage account, container, key (Entra auth, no shared key).
  backend "azurerm" {}
}

provider "azurerm" {
  # Subscription comes from ARM_SUBSCRIPTION_ID.
  storage_use_azuread = true
  features {
    cognitive_account {
      purge_soft_delete_on_destroy = false
    }
  }
}

provider "azapi" {}

variable "resource_group" {
  type = string
}

variable "location" {
  type    = string
  default = "koreacentral"
}

variable "ai_location" {
  description = "Region of the Foundry account. Its private endpoint stays in the stack VNet (cross-region PE)."
  type        = string
  default     = "koreacentral"
}

variable "chat_deployment" {
  description = "Create the gpt-6-sol deployment. false while the subscription has no GlobalStandard quota."
  type        = bool
  default     = true
}

variable "chat_sku" {
  description = "Pay-as-you-go deployment type: GlobalStandard | DataZoneStandard | Standard. No provisioned (PTU) SKUs."
  type        = string
  default     = "GlobalStandard"
}

variable "chat_capacity" {
  description = "Thousands of tokens per minute."
  type        = number
  default     = 50
}

variable "pg_sku" {
  description = "B_Standard_B1ms; B_Standard_B2s when B1ms hits SkuNotAvailable (regional capacity)."
  type        = string
  default     = "B_Standard_B1ms"
}

variable "pg_location" {
  type    = string
  default = "japaneast"
}

variable "knowledge_store" {
  description = "ai_search (Azure AI Search Basic + PE) | pgvector (reuse the app Postgres, no Search)"
  type        = string
  default     = "ai_search"
  validation {
    condition     = contains(["ai_search", "pgvector"], var.knowledge_store)
    error_message = "knowledge_store must be ai_search or pgvector."
  }
}

variable "embed_image_tag" {
  type    = string
  default = ""
}

variable "image_tag" {
  description = "Image tag used when an app is first created. Later rollouts are done by the workflow (az containerapp update)."
  type        = string
  default     = ""
}

variable "entra_client_id" {
  description = "App registration used by Container Apps built-in auth (web + Langfuse proxy)."
  type        = string
}

variable "entra_client_secret" {
  type      = string
  sensitive = true
}

variable "slack_webhook_url" {
  type      = string
  sensitive = true
  default   = ""
}

variable "langfuse_admin_email" {
  type    = string
  default = "admin@example.com"
}

locals {
  p    = "wlagent"
  e    = "stg"
  sfx  = "7311" # matches the ACR/storage created earlier; keeps globally unique names stable
  tags = { "azstack-project" = local.p, "azstack-env" = "staging", "managed-by" = "terraform" }

  search_on = var.knowledge_store == "ai_search"

  acr_name = "acr${local.p}${local.sfx}"
}

data "azurerm_client_config" "me" {}

data "azurerm_resource_group" "rg" {
  name = var.resource_group
}

locals {
  rg     = data.azurerm_resource_group.rg.name
  rg_id  = data.azurerm_resource_group.rg.id
  loc    = var.location
  tenant = data.azurerm_client_config.me.tenant_id
}

# Created by the earlier attempt; reused as-is.
resource "azurerm_container_registry" "acr" {
  name                = local.acr_name
  resource_group_name = local.rg
  location            = local.loc
  sku                 = "Basic"
  admin_enabled       = false
  tags                = merge(local.tags, { "azstack-env" = "shared", "managed-by" = "azstack" })

  lifecycle {
    ignore_changes = [tags]
  }
}

resource "azurerm_user_assigned_identity" "app" {
  name                = "id-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  tags                = local.tags
}

resource "azurerm_role_assignment" "acr_pull" {
  scope                = azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

resource "azurerm_log_analytics_workspace" "law" {
  name                = "log-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.tags
}

resource "azurerm_application_insights" "appi" {
  name                = "appi-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  workspace_id        = azurerm_log_analytics_workspace.law.id
  application_type    = "web"
  tags                = local.tags
}
