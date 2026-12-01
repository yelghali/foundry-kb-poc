param(
    [string]$PackageIndex = "https://pypi.org/simple"
)
$ErrorActionPreference = "Stop"
$values = azd env get-values --output json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Cannot read azd environment" }
az acr login --name $values.AZURE_CONTAINER_REGISTRY_NAME
if ($LASTEXITCODE -ne 0) { throw "Registry login failed" }
$image = "$($values.AZURE_CONTAINER_REGISTRY_ENDPOINT)/contract-hosted:demo"
docker build --platform linux/amd64 --build-arg "PIP_INDEX_URL=$PackageIndex" -t $image .\hosted
if ($LASTEXITCODE -ne 0) { throw "Container build failed" }
docker push $image
if ($LASTEXITCODE -ne 0) { throw "Container push failed" }
& .venv\Scripts\python.exe scripts\demo.py hosted
if ($LASTEXITCODE -ne 0) { throw "Hosted agent deployment failed" }
