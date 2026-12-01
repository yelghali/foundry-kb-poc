variable "subscription_id" { type = string }
variable "location" {
  type    = string
  default = "eastus2"
}
variable "environment_name" { type = string }
variable "principal_id" { type = string }
variable "search_location" {
  type    = string
  default = "swedencentral"
}

locals {
  suffix = substr(sha256("${var.subscription_id}-${var.environment_name}"), 0, 10)
  roles = {
    search_reader  = "1407120a-92aa-4202-b7e9-c0e197c71c8f"
    search_manager = "7ca78c08-252a-4471-8644-bb5ff32d4ba0"
    search_writer  = "8ebe5a00-799e-43f5-93ac-243d3dce84a7"
    openai_user    = "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"
    ai_developer   = "64702f94-c441-49e6-a78b-ef80e0188fee"
  }
}

resource "azurerm_resource_group" "demo" {
  name     = "rg-${var.environment_name}"
  location = var.location
  tags     = { "azd-env-name" = var.environment_name, purpose = "foundry-kb-repro" }
}

resource "azapi_resource" "foundry" {
  type      = "Microsoft.CognitiveServices/accounts@2025-06-01"
  name      = "fdykb${local.suffix}"
  parent_id = azurerm_resource_group.demo.id
  location  = var.location
  identity { type = "SystemAssigned" }
  body = {
    kind = "AIServices"
    sku  = { name = "S0" }
    properties = {
      customSubDomainName    = "fdykb${local.suffix}"
      allowProjectManagement = true
      publicNetworkAccess    = "Enabled"
      disableLocalAuth       = true
    }
  }
}

resource "azapi_resource" "project" {
  retry = {
    error_message_regex = ["RequestConflict"]
  }
  type      = "Microsoft.CognitiveServices/accounts/projects@2025-06-01"
  name      = "kb-repro"
  parent_id = azapi_resource.foundry.id
  location  = var.location
  identity { type = "SystemAssigned" }
  body = {
    properties = { displayName = "KB tool-call reproduction", description = "Synthetic contract retrieval demo" }
  }
}

resource "azapi_resource" "models" {
  retry = {
    error_message_regex = ["RequestConflict"]
  }
  for_each = {
    "gpt-4.1-mini"           = { version = "2025-04-14", capacity = 30 }
    "text-embedding-3-small" = { version = "1", capacity = 10 }
  }
  type      = "Microsoft.CognitiveServices/accounts/deployments@2025-06-01"
  name      = each.key
  parent_id = azapi_resource.foundry.id
  body = {
    sku = { name = "GlobalStandard", capacity = each.value.capacity }
    properties = {
      model                = { format = "OpenAI", name = each.key, version = each.value.version }
      versionUpgradeOption = "OnceNewDefaultVersionAvailable"
    }
  }
}

resource "azapi_resource" "search" {
  type      = "Microsoft.Search/searchServices@2025-05-01"
  name      = "srchkb${local.suffix}"
  parent_id = azurerm_resource_group.demo.id
  location  = var.search_location
  identity { type = "SystemAssigned" }
  body = {
    sku = { name = "basic" }
    properties = {
      replicaCount        = 1
      partitionCount      = 1
      hostingMode         = "Default"
      publicNetworkAccess = "enabled"
      disableLocalAuth    = true
      semanticSearch      = "free"
    }
  }
}

resource "azurerm_container_registry" "demo" {
  name                = "acrkb${local.suffix}"
  resource_group_name = azurerm_resource_group.demo.name
  location            = var.location
  sku                 = "Basic"
  admin_enabled       = false
}

resource "azurerm_role_assignment" "operator_search" {
  for_each           = toset(["search_reader", "search_manager", "search_writer"])
  scope              = azapi_resource.search.id
  role_definition_id = "/subscriptions/${var.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/${local.roles[each.key]}"
  principal_id       = var.principal_id
}

resource "azurerm_role_assignment" "project_search" {
  scope                = azapi_resource.search.id
  role_definition_name = "Search Index Data Reader"
  principal_id         = azapi_resource.project.identity[0].principal_id
}

resource "azurerm_role_assignment" "project_search_metadata" {
  scope                = azapi_resource.search.id
  role_definition_name = "Search Service Contributor"
  principal_id         = azapi_resource.project.identity[0].principal_id
}

resource "azurerm_role_assignment" "account_search" {
  for_each           = toset(["search_manager", "search_writer"])
  scope              = azapi_resource.search.id
  role_definition_id = "/subscriptions/${var.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/${local.roles[each.key]}"
  principal_id       = azapi_resource.foundry.identity[0].principal_id
}

resource "azurerm_role_assignment" "search_model" {
  scope                = azapi_resource.foundry.id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = azapi_resource.search.identity[0].principal_id
}

resource "azurerm_role_assignment" "operator_foundry" {
  for_each           = toset(["ai_developer", "openai_user"])
  scope              = azapi_resource.foundry.id
  role_definition_id = "/subscriptions/${var.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/${local.roles[each.key]}"
  principal_id       = var.principal_id
}

resource "azurerm_role_assignment" "project_pull" {
  scope                = azurerm_container_registry.demo.id
  role_definition_name = "AcrPull"
  principal_id         = azapi_resource.project.identity[0].principal_id
}

resource "azapi_resource" "kb_connection" {
  # ARM supports this preview auth type before the generated AzAPI schema.
  schema_validation_enabled = false
  type                      = "Microsoft.CognitiveServices/accounts/projects/connections@2025-10-01-preview"
  name                      = "kb-mcp"
  parent_id                 = azapi_resource.project.id
  body = {
    properties = {
      authType      = "ProjectManagedIdentity"
      category      = "RemoteTool"
      target        = "https://${azapi_resource.search.name}.search.windows.net/knowledgebases/contract-kb/mcp?api-version=2025-11-01-preview"
      isSharedToAll = true
      audience      = "https://search.azure.com/"
      metadata      = { ApiType = "Azure" }
    }
  }
}

resource "azapi_resource" "index_connection" {
  type      = "Microsoft.CognitiveServices/accounts/projects/connections@2025-10-01-preview"
  name      = "search-index"
  parent_id = azapi_resource.project.id
  body = {
    properties = {
      authType      = "AAD"
      category      = "CognitiveSearch"
      target        = "https://${azapi_resource.search.name}.search.windows.net"
      isSharedToAll = true
      metadata      = { ApiType = "Azure", ResourceId = azapi_resource.search.id }
    }
  }
}
