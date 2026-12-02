# infra/shared — 환경 공통: ACR(없을 때만) + GitHub OIDC 신원(ci.github_repo 가 있을 때만).
terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.80" }
  }
}

locals {
  s      = yamldecode(file("${path.root}/../../.azstack/stack.yaml"))
  p      = local.s.project
  tags   = { "azstack-project" = local.p, "azstack-env" = "shared", "managed-by" = "azstack" }
  acr_rg = try(local.s.acr.resource_group, local.s.resource_group.name)
  repo   = try(local.s.ci.github_repo, "")
}

provider "azurerm" {
  subscription_id = local.s.subscription
  features {}
}

data "azurerm_resource_group" "acr" {
  name = local.acr_rg
}

# DECISION : ACR 은 기존 공유 ACR 재사용이 기본(acr.existing=true). 이미지 경로는 <project>/<svc> 로 네임스페이스.
# WHY      : 삭제할 때 접두사 검색이 아니라 ledger 에 적힌 정확한 레포만 지운다(무관한 레포 삭제 실사고).
resource "azurerm_container_registry" "acr" {
  count               = try(local.s.acr.existing, true) ? 0 : 1
  name                = local.s.acr.name
  resource_group_name = local.acr_rg
  location            = data.azurerm_resource_group.acr.location
  sku                 = "Basic"
  admin_enabled       = false
  tags                = local.tags
}

data "azurerm_container_registry" "acr" {
  name                = local.s.acr.name
  resource_group_name = local.acr_rg
  depends_on          = [azurerm_container_registry.acr]
}

# DECISION : GitHub OIDC 는 Entra 앱이 아니라 UAMI 의 federated credential 로.
# WHY      : 앱 등록 권한(Entra) 없이 Azure RBAC 만으로 만들 수 있고, terraform destroy 로 대칭 삭제된다.
resource "azurerm_user_assigned_identity" "gh" {
  count               = local.repo != "" ? 1 : 0
  name                = "id-${local.p}-github"
  resource_group_name = local.s.resource_group.name
  location            = local.s.region
  tags                = local.tags
}

resource "azurerm_federated_identity_credential" "gh" {
  for_each                  = local.repo != "" ? toset(["staging", "prod"]) : toset([])
  name                      = "gh-${each.key}"
  user_assigned_identity_id = azurerm_user_assigned_identity.gh[0].id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = "https://token.actions.githubusercontent.com"
  subject                   = "repo:${local.repo}:environment:${each.key}"
}

data "azurerm_resource_group" "app" {
  name = local.s.resource_group.name
}

# CI 는 이미지 빌드 + az containerapp update 만 한다 → RG Contributor + AcrPush 면 충분(역할 부여 권한 없음).
resource "azurerm_role_assignment" "gh_rg" {
  count                = local.repo != "" ? 1 : 0
  scope                = data.azurerm_resource_group.app.id
  role_definition_name = "Contributor"
  principal_id         = azurerm_user_assigned_identity.gh[0].principal_id
}

resource "azurerm_role_assignment" "gh_acr" {
  count                = local.repo != "" ? 1 : 0
  scope                = data.azurerm_container_registry.acr.id
  role_definition_name = "AcrPush"
  principal_id         = azurerm_user_assigned_identity.gh[0].principal_id
}

output "acr_login_server" { value = data.azurerm_container_registry.acr.login_server }
output "github_client_id" { value = local.repo != "" ? azurerm_user_assigned_identity.gh[0].client_id : "" }
