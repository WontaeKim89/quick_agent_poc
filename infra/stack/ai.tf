# AI — ai.platform: foundry | openai | none
#
# DECISION : foundry = kind AIServices + project_management_enabled + Foundry 프로젝트.
#            openai  = kind OpenAI (OpenAI 모델만, 가장 단순).
# WHY      : AIServices 계정 하나가 OpenAI 모델과 비-OpenAI 모델(DeepSeek·Llama·Mistral·Cohere·xAI…)을
#            같은 엔드포인트로 서빙하고, 프로젝트 단위로 에이전트·평가·연결을 묶는다. Hub(ML workspace) 기반
#            구형 Foundry 는 Storage·KV 를 추가로 요구하므로 쓰지 않는다.
# GUARD    : 모델 버전은 여기 박지 않는다. stack.yaml 의 deployments 가 유일한 출처이고,
#            /azstack catalog 가 그 리전의 실제 카탈로그로 채운다(2026-10 기준 koreacentral 95종, 매달 바뀜).

locals {
  ai          = try(local.s.ai, {})
  ai_platform = try(local.ai.platform, "none")
  ai_on       = local.ai_platform != "none"
  ai_foundry  = local.ai_platform == "foundry"
  ai_auth     = try(local.ai.auth, "identity")
  ai_region   = try(local.ai.region, local.s.region)
  ai_name     = "${local.ai_foundry ? "aif" : "oai"}-${local.p}-${local.e}-${local.sfx}"
  ai_deployments = local.ai_on ? {
    for d in try(local.ai.deployments, []) : d.name => d
  } : {}
  # 앱이 쓰는 역할별 배포명 → AZURE_AI_DEPLOYMENT_<ROLE>
  ai_role_env = {
    for d in try(local.ai.deployments, []) :
    "AZURE_AI_DEPLOYMENT_${upper(replace(d.role, "-", "_"))}" => d.name
  }
}

resource "azurerm_cognitive_account" "ai" {
  count                         = local.ai_on ? 1 : 0
  name                          = local.ai_name
  resource_group_name           = local.rg
  location                      = local.ai_region
  kind                          = local.ai_foundry ? "AIServices" : "OpenAI"
  sku_name                      = "S0"
  custom_subdomain_name         = local.ai_name
  local_auth_enabled            = local.ai_auth == "key"
  public_network_access_enabled = !local.private
  project_management_enabled    = local.ai_foundry
  tags                          = local.tags

  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_cognitive_account_project" "proj" {
  count                = local.ai_foundry ? 1 : 0
  name                 = "proj-${local.p}-${local.e}"
  cognitive_account_id = azurerm_cognitive_account.ai[0].id
  location             = local.ai_region
  display_name         = "${local.p} ${var.env}"
  tags                 = local.tags

  identity {
    type = "SystemAssigned"
  }
}

# GUARD : 같은 계정에 배포를 동시에 만들면 409 RequestConflict 가 난다 → tf.sh 가 재계획·재적용 1회.
resource "azurerm_cognitive_deployment" "d" {
  for_each             = local.ai_deployments
  name                 = each.key
  cognitive_account_id = azurerm_cognitive_account.ai[0].id

  model {
    format  = each.value.format
    name    = each.value.model
    version = each.value.version
  }

  sku {
    name     = each.value.sku
    capacity = each.value.capacity
  }
}

# 키 없는 호출(DefaultAzureCredential + AZURE_CLIENT_ID). OpenAI 모델은 OpenAI User,
# 비-OpenAI 모델·프로젝트 API 는 Cognitive Services User. ("Azure AI User" 는 이 테넌트에 없음 — 2026-10 확인)
resource "azurerm_role_assignment" "ai" {
  for_each             = local.ai_on ? toset(local.ai_foundry ? ["Cognitive Services OpenAI User", "Cognitive Services User"] : ["Cognitive Services OpenAI User"]) : toset([])
  scope                = azurerm_cognitive_account.ai[0].id
  role_definition_name = each.key
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

locals {
  ai_env = local.ai_on ? merge(
    {
      AZURE_OPENAI_ENDPOINT = "https://${local.ai_name}.openai.azure.com/"
    },
    local.ai_foundry ? {
      AZURE_AI_INFERENCE_ENDPOINT = "https://${local.ai_name}.services.ai.azure.com/models"
      AZURE_AI_PROJECT_ENDPOINT   = "https://${local.ai_name}.services.ai.azure.com/api/projects/proj-${local.p}-${local.e}"
    } : {},
    local.ai_role_env,
  ) : {}
}
