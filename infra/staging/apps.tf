# Container Apps (VNet-integrated env):
#   web    agent API + chat UI     external, Entra sign-in, multiple revisions (0-traffic rollout)
#   embed  wt-e5 embedding server  external but only the NAT IP may call (the indexer egresses via NAT)
#   lf     Langfuse proxy (Caddy)  external, Entra sign-in -> VM 10.60.4.10:3000
#   job-wlagent-ops                manual ACA Job for in-VNet data work (see infra/ops.py)
#
# Images: Terraform creates apps with the quickstart image; the workflow rolls out <sha> images
# (az containerapp update), so image/port/probes are ignored here.

locals {
  acr             = azurerm_container_registry.acr.login_server
  knowledge_env   = local.search_on ? "azure_ai_search" : "pgvector"
  search_endpoint = local.search_on ? "https://${azurerm_search_service.search[0].name}.search.windows.net" : ""

  app_env = merge(local.otel_env, {
    APP_ENV                  = "staging"
    API_AUTH                 = "none" # Entra (built-in auth) guards the ingress
    AGENT                    = "domains/insurance-example"
    SERVICE_NAME             = "wl-agent"
    LLM_DEFAULT              = "main"
    CHECKPOINTER             = "postgres"
    KNOWLEDGE_STORE          = local.knowledge_env
    AZURE_SEARCH_ENDPOINT    = local.search_endpoint
    EMBEDDING_BASE_URL       = "http://ca-${local.p}-embed-${local.e}/v1"
    EMBEDDING_TIMEOUT        = "120" # the embed app scales from zero; the first call loads the model
    AZURE_CLIENT_ID          = azurerm_user_assigned_identity.app.client_id
    AZURE_OPENAI_ENDPOINT    = "https://${azurerm_cognitive_account.ai.custom_subdomain_name}.openai.azure.com/"
    AZURE_AI_DEPLOYMENT_CHAT = "gpt-6-sol"
  })
  app_secrets = merge(
    {
      "database-url" = { env = "DATABASE_URL", value = local.pg_url }
      "otel-headers" = { env = "OTEL_EXPORTER_OTLP_TRACES_HEADERS", value = local.otel_headers }
    },
    var.slack_webhook_url != "" ? { "slack-webhook" = { env = "SLACK_WEBHOOK_URL", value = var.slack_webhook_url } } : {},
  )

  apps = {
    web   = { port = 8000, image = "api", cpu = 1.0, memory = "2Gi", mode = "Multiple" }
    embed = { port = 8090, image = "embed", cpu = 2.0, memory = "4Gi", mode = "Single" }
    lf    = { port = 8080, image = "", cpu = 0.25, memory = "0.5Gi", mode = "Single" }
  }
}

resource "azurerm_container_app_environment" "cae" {
  name                       = "cae-${local.p}-${local.e}"
  resource_group_name        = local.rg
  location                   = local.loc
  log_analytics_workspace_id = azurerm_log_analytics_workspace.law.id
  infrastructure_subnet_id   = azurerm_subnet.aca.id
  tags                       = local.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }

  lifecycle {
    ignore_changes = [infrastructure_resource_group_name]
  }
  depends_on = [azurerm_subnet_nat_gateway_association.nat]
}

resource "azurerm_container_app" "svc" {
  for_each                     = local.apps
  name                         = "ca-${local.p}-${each.key}-${local.e}"
  container_app_environment_id = azurerm_container_app_environment.cae.id
  resource_group_name          = local.rg
  revision_mode                = each.value.mode
  workload_profile_name        = "Consumption"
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
    for_each = each.key == "web" ? local.app_secrets : {}
    content {
      name  = secret.key
      value = secret.value.value
    }
  }
  dynamic "secret" {
    for_each = contains(["web", "lf"], each.key) ? [1] : []
    content {
      name  = "microsoft-provider-authentication-secret"
      value = var.entra_client_secret
    }
  }
  # Stored only so the operator can read it: az containerapp secret show ... --secret-name langfuse-admin-password
  dynamic "secret" {
    for_each = each.key == "lf" ? [1] : []
    content {
      name  = "langfuse-admin-password"
      value = random_password.lf["admin"].result
    }
  }

  template {
    min_replicas = 0
    max_replicas = each.key == "embed" ? 5 : 3

    container {
      name    = each.key
      image   = each.key == "lf" ? "docker.io/library/caddy:2" : (var.image_tag == "" ? "mcr.microsoft.com/k8se/quickstart:latest" : "${local.acr}/${local.p}/${each.value.image}:${each.key == "embed" ? var.embed_image_tag : var.image_tag}")
      command = each.key == "lf" ? ["caddy", "reverse-proxy", "--from", ":8080", "--to", "${local.langfuse_ip}:3000"] : null
      cpu     = each.value.cpu
      memory  = each.value.memory

      dynamic "env" {
        # LANGFUSE_UI_URL: web only (UI links to traces); the ops job talks to the VM directly
        for_each = each.key == "web" ? merge(local.app_env, { LANGFUSE_UI_URL = local.langfuse_url }) : {}
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = each.key == "web" ? local.app_secrets : {}
        content {
          name        = env.value.env
          secret_name = env.key
        }
      }
    }

    http_scale_rule {
      name = "http"
      # embedding is CPU-bound: add a replica per 4 concurrent requests
      concurrent_requests = each.key == "embed" ? "4" : "50"
    }
  }

  ingress {
    external_enabled = true
    target_port      = each.key == "lf" || var.image_tag != "" ? each.value.port : 80

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }

    # embed: the indexer comes in through the NAT IP; web and the ops job call it inside the
    # environment, so their source is the Container Apps subnet.
    dynamic "ip_security_restriction" {
      for_each = each.key == "embed" ? { nat = "${azurerm_public_ip.nat.ip_address}/32", aca = local.snet.aca } : {}
      content {
        name             = ip_security_restriction.key
        action           = "Allow"
        ip_address_range = ip_security_restriction.value
      }
    }
  }

  lifecycle {
    ignore_changes = [
      template[0].container[0].image,
      template[0].container[0].liveness_probe,
      template[0].container[0].readiness_probe,
      ingress[0].target_port,
      ingress[0].traffic_weight,
    ]
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# Built-in auth (Easy Auth) with Entra for web and the Langfuse proxy. /healthz stays open for the
# workflow's health gate.
resource "azapi_resource" "auth" {
  for_each  = toset(["web", "lf"])
  type      = "Microsoft.App/containerApps/authConfigs@2024-03-01"
  name      = "current"
  parent_id = azurerm_container_app.svc[each.key].id
  body = {
    properties = {
      platform = { enabled = true }
      globalValidation = {
        unauthenticatedClientAction = "RedirectToLoginPage"
        redirectToProvider          = "azureactivedirectory"
        excludedPaths               = ["/healthz"]
      }
      identityProviders = {
        azureActiveDirectory = {
          enabled = true
          registration = {
            clientId                = var.entra_client_id
            clientSecretSettingName = "microsoft-provider-authentication-secret"
            openIdIssuer            = "https://login.microsoftonline.com/${local.tenant}/v2.0"
          }
          validation = {
            allowedAudiences = ["api://${var.entra_client_id}", var.entra_client_id]
          }
        }
      }
    }
  }
}

resource "azurerm_container_app_job" "ops" {
  name                         = "job-${local.p}-ops"
  container_app_environment_id = azurerm_container_app_environment.cae.id
  resource_group_name          = local.rg
  location                     = local.loc
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 3600
  replica_retry_limit          = 0
  tags                         = local.tags

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  registry {
    server   = local.acr
    identity = azurerm_user_assigned_identity.app.id
  }

  dynamic "secret" {
    for_each = merge(local.app_secrets, { "langfuse-sk" = { env = "LANGFUSE_SECRET_KEY", value = local.langfuse_sk } })
    content {
      name  = secret.key
      value = secret.value.value
    }
  }

  template {
    container {
      name    = "ops"
      image   = var.image_tag == "" ? "mcr.microsoft.com/k8se/quickstart:latest" : "${local.acr}/${local.p}/api:${var.image_tag}"
      command = ["python", "ops.py"]
      args    = ["all"]
      cpu     = 1.0
      memory  = "2Gi"

      dynamic "env" {
        for_each = merge(local.app_env, {
          LANGFUSE_HOST       = "http://${local.langfuse_ip}:3000"
          LANGFUSE_PUBLIC_KEY = local.langfuse_pk

        })
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = merge(local.app_secrets, { "langfuse-sk" = { env = "LANGFUSE_SECRET_KEY" } })
        content {
          name        = env.value.env
          secret_name = env.key
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image, template[0].container[0].args]
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}
