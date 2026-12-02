# infra/envs/staging — azstack 이 생성. 손대지 말고 .azstack/stack.yaml 을 고친다.
terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.80" }
    azapi   = { source = "azure/azapi", version = "~> 2.0" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
  # state 는 로컬(모바일 IP 변동으로 원격 state init 403 이 반복됐다). 백업은 tf.sh 가 .azstack/state-backups 에.
}

locals {
  stack = yamldecode(file("${path.root}/../../../.azstack/stack.yaml"))
}

provider "azurerm" {
  subscription_id = local.stack.subscription
  features {
    key_vault {
      # purge 권한이 없으면 destroy 가 실패한다 → purge 는 down.sh 가 best-effort 로
      purge_soft_delete_on_destroy = false
    }
    cognitive_account {
      purge_soft_delete_on_destroy = false
    }
  }
}

provider "azapi" {
  subscription_id = local.stack.subscription
}

variable "image_tag" {
  type    = string
  default = ""
}

module "stack" {
  source    = "../../stack"
  stack     = local.stack
  env       = "staging"
  image_tag = var.image_tag
}

output "resource_group" { value = module.stack.resource_group }
output "apps" { value = module.stack.apps }
output "key_vault" { value = module.stack.key_vault }
output "ai" { value = module.stack.ai }
output "soft_delete_names" { value = module.stack.soft_delete_names }
output "network" { value = module.stack.network }
