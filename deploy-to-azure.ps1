# ============================================================================
# PowerShell Deployment Script for Windows
# Build, push, and deploy the LuaLaTeX PDF Generation service to Azure
# ============================================================================

# Load configuration from azure-config.env.example
Get-Content azure-config.env.example | ForEach-Object {
    if ($_ -match '^([^#][^=]+)=(.*)$') {
        $name = $matches[1].Trim()
        $value = $matches[2].Trim()
        Set-Variable -Name $name -Value $value -Scope Script
    }
}

Write-Host "🚀 Starting Azure deployment for Saarthi Market Intelligence" -ForegroundColor Green

# Step 1: Build Docker image
Write-Host "📦 Building Docker image..." -ForegroundColor Cyan
docker build -t "${IMAGE_NAME}:${IMAGE_TAG}" .

# Step 2: Tag image for Azure Container Registry
Write-Host "🏷️  Tagging image for ACR..." -ForegroundColor Cyan
docker tag "${IMAGE_NAME}:${IMAGE_TAG}" "${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}"

# Step 3: Login to Azure Container Registry
Write-Host "🔐 Logging into Azure Container Registry..." -ForegroundColor Cyan
az acr login --name $ACR_NAME

# Step 4: Push image to ACR
Write-Host "⬆️  Pushing image to ACR..." -ForegroundColor Cyan
docker push "${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}"

# Step 5: Create Resource Group (if not exists)
Write-Host "📁 Creating/verifying resource group..." -ForegroundColor Cyan
az group create --name $RESOURCE_GROUP --location $LOCATION

# Step 6: Create Container App Environment (if not exists)
Write-Host "🌍 Creating/verifying Container App Environment..." -ForegroundColor Cyan
try {
    az containerapp env create `
        --name $CONTAINER_APP_ENV `
        --resource-group $RESOURCE_GROUP `
        --location $LOCATION
} catch {
    Write-Host "Environment already exists, continuing..." -ForegroundColor Yellow
}

# Step 7: Deploy Container App
Write-Host "🚢 Deploying Container App..." -ForegroundColor Cyan
try {
    az containerapp create `
        --name $CONTAINER_APP_NAME `
        --resource-group $RESOURCE_GROUP `
        --environment $CONTAINER_APP_ENV `
        --image "${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}" `
        --target-port $APP_PORT `
        --ingress external `
        --registry-server $ACR_LOGIN_SERVER `
        --cpu $CPU `
        --memory $MEMORY `
        --min-replicas $MIN_REPLICAS `
        --max-replicas $MAX_REPLICAS
} catch {
    Write-Host "Updating existing Container App..." -ForegroundColor Yellow
    az containerapp update `
        --name $CONTAINER_APP_NAME `
        --resource-group $RESOURCE_GROUP `
        --image "${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}"
}

# Step 8: Set environment variables (secrets)
Write-Host "🔧 Configuring environment variables..." -ForegroundColor Cyan
Write-Host "⚠️  Please set the following secrets manually via Azure Portal:" -ForegroundColor Yellow
Write-Host "  - ANTHROPIC_ENDPOINT"
Write-Host "  - ANTHROPIC_API_KEY"
Write-Host "  - AZURE_STORAGE_CONNECTION_STRING"
Write-Host ""
Write-Host "Use this command to set secrets:"
Write-Host "az containerapp secret set --name $CONTAINER_APP_NAME --resource-group $RESOURCE_GROUP --secrets key=value"

# Step 9: Get application URL
Write-Host "✅ Deployment complete!" -ForegroundColor Green
$APP_URL = az containerapp show `
    --name $CONTAINER_APP_NAME `
    --resource-group $RESOURCE_GROUP `
    --query properties.configuration.ingress.fqdn `
    --output tsv

Write-Host ""
Write-Host "🌐 Application URL: https://$APP_URL" -ForegroundColor Green
Write-Host "🏥 Health check: https://$APP_URL/health" -ForegroundColor Green
Write-Host "📚 API docs: https://$APP_URL/docs" -ForegroundColor Green
