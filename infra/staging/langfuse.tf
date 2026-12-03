# Self-hosted Langfuse v3 (official docker compose: web, worker, Postgres, ClickHouse, Redis, MinIO)
# on one VM with no public IP. Users reach it through ca-wlagent-lf-stg (Entra sign-in, then Caddy
# to 10.60.4.10:3000). The agent sends OTLP spans straight to the VM inside the VNet.
#
# cloud-init runs once. Later changes: az vm run-command invoke (control plane, no SSH).
# Sign-up is off; the only account is the init user (password: Container App secret
# `langfuse-admin-password` on ca-wlagent-lf-stg).

locals {
  langfuse_version = "v3.227.1"
  langfuse_url     = "https://ca-${local.p}-lf-${local.e}.${azurerm_container_app_environment.cae.default_domain}"
  langfuse_pk      = "pk-lf-${random_password.lf["pk"].result}"
  langfuse_sk      = "sk-lf-${random_password.lf["sk"].result}"
  otel_env = {
    OTEL_EXPORTER = "otlp"
    OTEL_ENDPOINT = "http://${local.langfuse_ip}:3000/api/public/otel/v1/traces"
  }
  # OTLP exporter reads this when no headers are configured (value is URL-decoded).
  otel_headers = "Authorization=Basic%20${base64encode("${local.langfuse_pk}:${local.langfuse_sk}")}"
}

resource "random_password" "lf" {
  for_each = toset(["pk", "sk", "nextauth", "salt", "pg", "clickhouse", "redis", "minio", "admin"])
  length   = 32
  special  = false
}

resource "random_id" "lf_encryption" {
  byte_length = 32
}

resource "random_password" "vm_admin" {
  length = 32
}

resource "azurerm_network_interface" "lf" {
  name                = "nic-${local.p}-lf-${local.e}"
  resource_group_name = local.rg
  location            = local.loc
  tags                = local.tags

  ip_configuration {
    name                          = "ipconfig"
    subnet_id                     = azurerm_subnet.vm.id
    private_ip_address_allocation = "Static"
    private_ip_address            = local.langfuse_ip
  }
}

resource "azurerm_linux_virtual_machine" "lf" {
  name                            = "vm-${local.p}-lf-${local.e}"
  resource_group_name             = local.rg
  location                        = local.loc
  size                            = "Standard_D4as_v5" # policy allows B2, D2/D4/D8, F2/F4/F8 only
  admin_username                  = "azadmin"
  admin_password                  = random_password.vm_admin.result
  disable_password_authentication = false
  network_interface_ids           = [azurerm_network_interface.lf.id]
  tags                            = local.tags

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
    disk_size_gb         = 64
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }

  custom_data = base64encode(templatefile("${path.module}/langfuse-cloud-init.yaml", {
    version        = local.langfuse_version
    nextauth_url   = local.langfuse_url
    nextauth       = random_password.lf["nextauth"].result
    salt           = random_password.lf["salt"].result
    encryption_key = random_id.lf_encryption.hex
    pg             = random_password.lf["pg"].result
    clickhouse     = random_password.lf["clickhouse"].result
    redis          = random_password.lf["redis"].result
    minio          = random_password.lf["minio"].result
    pk             = local.langfuse_pk
    sk             = local.langfuse_sk
    admin_email    = var.langfuse_admin_email
    admin_password = random_password.lf["admin"].result
  }))

  # Changing custom_data would rebuild the VM and lose traces; edit via run-command instead.
  # identity: subscription policy (Guest Configuration) attaches a system-assigned identity.
  lifecycle {
    ignore_changes = [custom_data, identity]
  }

  depends_on = [azurerm_subnet_nat_gateway_association.nat]
}
