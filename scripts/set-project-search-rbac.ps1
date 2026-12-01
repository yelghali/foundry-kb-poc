param(
    [Parameter(Mandatory)][string]$ProjectResourceId,
    [Parameter(Mandatory)][string]$SearchResourceId,
    [switch]$IncludeNativeIndex
)
$ErrorActionPreference = "Stop"
$project = az rest --method get --url "https://management.azure.com$($ProjectResourceId.TrimEnd('/'))?api-version=2025-06-01" --output json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Cannot read the Foundry project" }
$principalId = $project.identity.principalId
if (!$principalId) { throw "Project has no system-assigned managed identity principalId" }
$roles = @("Search Index Data Reader")
if ($IncludeNativeIndex) {
    $roles += "Search Service Contributor", "Search Index Data Contributor"
}
$existing = @(az role assignment list --scope $SearchResourceId --query "[?principalId=='$principalId'].roleDefinitionName" --output json | ConvertFrom-Json)
if ($LASTEXITCODE -ne 0) { throw "Cannot inspect existing Search role assignments" }
foreach ($role in $roles) {
    if ($existing -contains $role) {
        Write-Host "Already assigned: '$role' to project principal $principalId."
        continue
    }
    az role assignment create --assignee-object-id $principalId --assignee-principal-type ServicePrincipal --role $role --scope $SearchResourceId --output none
    if ($LASTEXITCODE -ne 0) { throw "Failed to assign $role to project principal $principalId" }
    Write-Host "Assigned '$role' to project principal $principalId at Search service scope."
}
Write-Host "Allow several minutes for RBAC propagation. This does not change the connection's authentication identity."
