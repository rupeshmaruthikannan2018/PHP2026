# The same shop on Azure.
resource "azurerm_resource_group" "shop" {
  name     = "shop"
  location = "westeurope"
}

resource "azurerm_user_assigned_identity" "deploy" {
  name                = "deploy"
  resource_group_name = azurerm_resource_group.shop.name
  location            = "westeurope"
}
resource "azurerm_role_assignment" "deploy" {
  scope                = azurerm_resource_group.shop.id
  role_definition_name = "Contributor" # "just for the launch"
  principal_id         = azurerm_user_assigned_identity.deploy.principal_id
}

resource "azurerm_user_assigned_identity" "nightly" {
  name                = "nightly"
  resource_group_name = azurerm_resource_group.shop.name
  location            = "westeurope"
}
resource "azurerm_role_definition" "nightly" {
  name  = "Nightly jobs"
  scope = azurerm_resource_group.shop.id

  permissions {
    actions = [
      "Microsoft.Compute/virtualMachines/*", # start and stop
      "Microsoft.Storage/storageAccounts/listKeys/action",
      "Microsoft.Authorization/roleAssignments/write",
      "*/read",
    ]
  }
}
resource "azurerm_role_assignment" "nightly" {
  scope              = azurerm_resource_group.shop.id
  role_definition_id = azurerm_role_definition.nightly.role_definition_resource_id
  principal_id       = azurerm_user_assigned_identity.nightly.principal_id
}

resource "azurerm_storage_account" "files" {
  name                     = "shopfiles"
  resource_group_name      = azurerm_resource_group.shop.name
  location                 = "westeurope"
  account_tier             = "Standard"
  account_replication_type = "LRS"
  tags                     = { sensitivity = "high" }
}
resource "azurerm_monitor_diagnostic_setting" "files" {
  name                       = "all"
  target_resource_id         = "${azurerm_storage_account.files.id}/blobServices/default"
  log_analytics_workspace_id = "/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/shop/providers/Microsoft.OperationalInsights/workspaces/logs"
  enabled_log { category = "StorageRead" }
  enabled_log { category = "StorageWrite" }
  enabled_log { category = "StorageDelete" }
}

resource "azurerm_user_assigned_identity" "reports" {
  name                = "reports"
  resource_group_name = azurerm_resource_group.shop.name
  location            = "westeurope"
}
resource "azurerm_role_assignment" "reports" {
  scope                = azurerm_storage_account.files.id
  role_definition_name = "Storage Blob Data Owner"
  principal_id         = azurerm_user_assigned_identity.reports.principal_id
}
