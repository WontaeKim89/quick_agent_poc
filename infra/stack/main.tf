# azstack stack — 환경 하나(staging|prod)의 전체 리소스.
# 입력은 .azstack/stack.yaml 한 장. tfvars 를 쓰지 않으므로 "tfvars 없이 plan → 가짜 replace drift" 가 구조적으로 생기지 않는다.
terraform {
  required_providers {
    azurerm = { source = "hashicorp/azurerm" }
    azapi   = { source = "azure/azapi" }
    random  = { source = "hashicorp/random" }
  }
}

variable "stack" {
  type = any
}

variable "env" {
  type = string
  validation {
    condition     = contains(["staging", "prod"], var.env)
    error_message = "env 는 staging 또는 prod."
  }
}

variable "image_tag" {
  description = "Container App 최초 생성 시 이미지 태그. 비면 quickstart 이미지(80 포트)로 만든다. 이후 이미지는 az containerapp update 가 바꾼다."
  type        = string
  default     = ""
}

locals {
  s   = var.stack
  p   = local.s.project
  e   = var.env == "prod" ? "prod" : "stg"
  sfx = random_string.sfx.result

  # 모든 리소스에 붙는다. 삭제의 두 번째 장부(태그 스윕)가 이 값으로 찾는다.
  tags = { "azstack-project" = local.p, "azstack-env" = var.env, "managed-by" = "azstack" }

  size = {
    staging = { min = 0, max = 3, pg_sku = "B_Standard_B1ms", pg_backup = 7, log_days = 30 }
    prod    = { min = 1, max = 10, pg_sku = "B_Standard_B2s", pg_backup = 35, log_days = 90 }
  }[var.env]

  rg_existing = try(local.s.resource_group.existing, true)
  # 기존 RG 를 쓰지 않으면 환경별 RG 를 새로 만든다(구독 스코프 권한 필요).
  rg_new_name = "rg-${local.p}-${local.e}"

  # network.exposure: saas(인터넷 공개) | hybrid(공개 앱 + 사설 백엔드) | closed(폐쇄망 — 인터넷 노출 0)
  exposure = try(local.s.network.exposure, "saas")
  closed   = local.exposure == "closed"
  # hybrid·closed 는 데이터·비밀·AI 를 반드시 사설망으로. saas 는 network.mode 로 고른다.
  private   = local.exposure != "saas" || try(local.s.network.mode, "public") == "private"
  data_kind = try(local.s.data.kind, "none")

  access_mode = try(local.s.access.mode, "ip-allowlist")
  allow_ips   = try(local.s.access.allow, [])
}

resource "random_string" "sfx" {
  length  = 4
  upper   = false
  special = false
}

# GUARD : 개인 구독은 RG 하나에만 Owner — RG 생성은 403 AuthorizationFailed. 기본은 기존 RG 참조.
resource "azurerm_resource_group" "rg" {
  count    = local.rg_existing ? 0 : 1
  name     = local.rg_new_name
  location = local.s.region
  tags     = local.tags
}

data "azurerm_resource_group" "rg" {
  count = local.rg_existing ? 1 : 0
  name  = local.s.resource_group.name
}

locals {
  rg    = local.rg_existing ? data.azurerm_resource_group.rg[0].name : azurerm_resource_group.rg[0].name
  rg_id = local.rg_existing ? data.azurerm_resource_group.rg[0].id : azurerm_resource_group.rg[0].id
}

data "azurerm_client_config" "me" {}

data "azurerm_container_registry" "acr" {
  name                = local.s.acr.name
  resource_group_name = try(local.s.acr.resource_group, local.s.resource_group.name)
}

# 앱이 쓰는 신원 하나. ACR pull · Key Vault 읽기 · AI 호출 전부 이 UAMI 로 — 키 파일 0.
resource "azurerm_user_assigned_identity" "app" {
  name                = "id-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  tags                = local.tags
}

# GUARD : 관리형 ID 로 이미지를 당기려면 AcrPull 필수 ('unable to pull image using Managed identity').
resource "azurerm_role_assignment" "acr_pull" {
  scope                = data.azurerm_container_registry.acr.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

resource "azurerm_log_analytics_workspace" "law" {
  name                = "log-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  sku                 = "PerGB2018"
  retention_in_days   = local.size.log_days
  tags                = local.tags
}

resource "azurerm_application_insights" "appi" {
  name                = "appi-${local.p}-${local.e}"
  resource_group_name = local.rg
  location            = local.s.region
  workspace_id        = azurerm_log_analytics_workspace.law.id
  application_type    = "web"
  tags                = local.tags
}

# DECISION : RBAC 모드 Key Vault. 비밀 값은 azapi(ARM 관리 평면)로 넣는다.
# WHY      : 데이터 평면(az keyvault secret set)은 private 모드·IP 정책에서 막힌다. ARM 경로는 항상 열려 있다.
# LIMIT    : public 모드에서 KV 네트워크는 Allow(인증은 RBAC 만). Container Apps 가 KV 를 읽을 고정 IP 가 없어서다.
#            완전히 닫으려면 network.mode=private.
resource "azurerm_key_vault" "kv" {
  name                          = "kv-${local.p}-${local.e}-${local.sfx}"
  resource_group_name           = local.rg
  location                      = local.s.region
  tenant_id                     = data.azurerm_client_config.me.tenant_id
  sku_name                      = "standard"
  rbac_authorization_enabled    = true
  purge_protection_enabled      = false
  soft_delete_retention_days    = 7
  public_network_access_enabled = !local.private
  tags                          = local.tags

  network_acls {
    default_action = local.private ? "Deny" : "Allow"
    bypass         = "AzureServices"
  }
}

resource "azurerm_role_assignment" "kv_read" {
  scope                = azurerm_key_vault.kv.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

locals {
  # 키 목록은 민감값과 분리해 둔다(for_each 는 민감한 키를 받지 못한다).
  secret_names = concat(
    ["appi-conn"],
    local.data_kind == "postgres" ? ["database-url"] : [],
    local.data_kind == "cosmos" ? ["cosmos-conn"] : [],
    local.ai_on && local.ai_auth == "key" ? ["ai-key"] : [],
  )
  secret_values = merge(
    { "appi-conn" = azurerm_application_insights.appi.connection_string },
    local.data_kind == "postgres" ? { "database-url" = local.pg_url } : {},
    local.data_kind == "cosmos" ? { "cosmos-conn" = local.cosmos_conn } : {},
    local.ai_on && local.ai_auth == "key" ? { "ai-key" = azurerm_cognitive_account.ai[0].primary_access_key } : {},
  )
}

resource "azapi_resource" "secret" {
  for_each  = toset(local.secret_names)
  type      = "Microsoft.KeyVault/vaults/secrets@2023-07-01"
  name      = each.key
  parent_id = azurerm_key_vault.kv.id
  sensitive_body = {
    properties = { value = local.secret_values[each.key] }
  }
}
