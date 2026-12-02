# Container Apps — services[] 하나당 앱 하나.

locals {
  services = { for svc in local.s.services : svc.name => svc }
  acr      = data.azurerm_container_registry.acr.login_server

  base_env = merge(
    { AZURE_CLIENT_ID = azurerm_user_assigned_identity.app.client_id },
    local.ai_env,
  )
  # 비밀 → 앱 env 이름
  secret_env = {
    "appi-conn"    = "APPLICATIONINSIGHTS_CONNECTION_STRING"
    "database-url" = "DATABASE_URL"
    "cosmos-conn"  = "COSMOS_CONNECTION_STRING"
    "ai-key"       = "AZURE_OPENAI_API_KEY"
  }
}

resource "azurerm_container_app_environment" "cae" {
  name                       = "cae-${local.p}-${local.e}"
  resource_group_name        = local.rg
  location                   = local.s.region
  log_analytics_workspace_id = azurerm_log_analytics_workspace.law.id
  infrastructure_subnet_id   = local.private ? azurerm_subnet.cae[0].id : null
  # 폐쇄망: 환경 진입점이 VNet 사설 IP 뿐. 앱 FQDN 은 network.tf 의 private DNS 로 풀린다.
  internal_load_balancer_enabled = local.closed ? true : null
  tags                           = local.tags

  dynamic "workload_profile" {
    for_each = local.private ? [1] : []
    content {
      name                  = "Consumption"
      workload_profile_type = "Consumption"
    }
  }

  # GUARD : Azure 자동 필드 drift
  lifecycle {
    ignore_changes = [infrastructure_resource_group_name, workload_profile]
  }
}

resource "azurerm_container_app" "svc" {
  for_each                     = local.services
  name                         = "ca-${local.p}-${each.key}-${local.e}"
  container_app_environment_id = azurerm_container_app_environment.cae.id
  resource_group_name          = local.rg
  revision_mode                = "Single"
  workload_profile_name        = local.private ? "Consumption" : null
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  registry {
    server   = local.acr
    identity = azurerm_user_assigned_identity.app.id
  }

  dynamic "secret" {
    for_each = toset(local.secret_names)
    content {
      name                = secret.key
      key_vault_secret_id = "${azurerm_key_vault.kv.vault_uri}secrets/${secret.key}"
      identity            = azurerm_user_assigned_identity.app.id
    }
  }

  template {
    min_replicas = local.size.min
    max_replicas = local.size.max

    container {
      name   = each.key
      image  = var.image_tag == "" ? "mcr.microsoft.com/k8se/quickstart:latest" : "${local.acr}/${local.p}/${each.key}:${var.image_tag}"
      cpu    = try(each.value.cpu, 0.5)
      memory = try(each.value.memory, "1Gi")

      dynamic "env" {
        for_each = merge(local.base_env, try(each.value.env, {}))
        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = toset(local.secret_names)
        content {
          name        = local.secret_env[env.key]
          secret_name = env.key
        }
      }

      # 이미지가 실제 앱일 때만 헬스체크(quickstart 이미지는 80 포트·경로 없음)
      dynamic "liveness_probe" {
        for_each = var.image_tag != "" && try(each.value.health, "") != "" ? [1] : []
        content {
          path      = each.value.health
          port      = each.value.port
          transport = "HTTP"
        }
      }
      dynamic "readiness_probe" {
        for_each = var.image_tag != "" && try(each.value.health, "") != "" ? [1] : []
        content {
          path      = each.value.health
          port      = each.value.port
          transport = "HTTP"
        }
      }
    }

    http_scale_rule {
      name                = "http"
      concurrent_requests = "50"
    }
  }

  ingress {
    external_enabled = try(each.value.ingress, "external") == "external"
    target_port      = var.image_tag == "" ? 80 : each.value.port

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }

    dynamic "ip_security_restriction" {
      for_each = local.access_mode == "ip-allowlist" && try(each.value.ingress, "external") == "external" ? local.allow_ips : []
      content {
        name             = "allow-${replace(replace(ip_security_restriction.value, ".", "-"), "/", "_")}"
        action           = "Allow"
        ip_address_range = ip_security_restriction.value
      }
    }
  }

  # DECISION : 최초 생성 후 이미지는 az containerapp update(up.sh·CI)가 바꾼다.
  # WHY      : state 가 로컬이라 CI 가 terraform 을 돌릴 수 없다. 이미지만 TF 밖에서 움직이게 해 drift 를 없앤다.
  lifecycle {
    ignore_changes = [template[0].container[0].image, ingress[0].target_port, template[0].container[0].liveness_probe, template[0].container[0].readiness_probe]
  }

  depends_on = [azurerm_role_assignment.acr_pull, azurerm_role_assignment.kv_read, azapi_resource.secret]
}

# access.mode=entra — Container Apps 내장 인증(Easy Auth). 앱 등록은 사람이 미리 만들고 client id 만 받는다.
# redirect URI 추가는 up.sh 가 하고 ledger 에 남긴다(삭제 때 원복).
resource "azapi_resource" "auth" {
  for_each  = local.access_mode == "entra" ? { for k, v in local.services : k => v if try(v.ingress, "external") == "external" } : {}
  type      = "Microsoft.App/containerApps/authConfigs@2024-03-01"
  name      = "current"
  parent_id = azurerm_container_app.svc[each.key].id
  body = {
    properties = {
      platform = { enabled = true }
      globalValidation = {
        unauthenticatedClientAction = "RedirectToLoginPage"
        redirectToProvider          = "azureactivedirectory"
      }
      identityProviders = {
        azureActiveDirectory = {
          enabled = true
          registration = {
            clientId     = local.s.access.entra_client_id
            openIdIssuer = "https://login.microsoftonline.com/${data.azurerm_client_config.me.tenant_id}/v2.0"
          }
          validation = {
            allowedAudiences = ["api://${local.s.access.entra_client_id}", local.s.access.entra_client_id]
          }
        }
      }
    }
  }
}
