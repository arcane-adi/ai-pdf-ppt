#!/bin/bash
# ============================================================================
# Azure Deployment Script
# Build, push, and deploy the LuaLaTeX PDF Generation service to Azure
# ============================================================================

set -e  # Exit on error

# Load configuration
source azure-config.env.example

echo "🚀 Starting Azure deployment for Saarthi Market Intelligence"

# Step 1: Build Docker image
echo "📦 Building Docker image..."
docker build -t ${IMAGE_NAME}:${IMAGE_TAG} .

# Step 2: Tag image for Azure Container Registry
echo "🏷️  Tagging image for ACR..."
docker tag ${IMAGE_NAME}:${IMAGE_TAG} ${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}

# Step 3: Login to Azure Container Registry
echo "🔐 Logging into Azure Container Registry..."
az acr login --name ${ACR_NAME}

# Step 4: Push image to ACR
echo "⬆️  Pushing image to ACR..."
docker push ${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}

# Step 5: Create Resource Group (if not exists)
echo "📁 Creating/verifying resource group..."
az group create \
  --name ${RESOURCE_GROUP} \
  --location ${LOCATION}

# Step 6: Create Container App Environment (if not exists)
echo "🌍 Creating/verifying Container App Environment..."
az containerapp env create \
  --name ${CONTAINER_APP_ENV} \
  --resource-group ${RESOURCE_GROUP} \
  --location ${LOCATION} \
  || echo "Environment already exists, continuing..."

# Step 7: Deploy Container App
echo "🚢 Deploying Container App..."
az containerapp create \
  --name ${CONTAINER_APP_NAME} \
  --resource-group ${RESOURCE_GROUP} \
  --environment ${CONTAINER_APP_ENV} \
  --image ${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG} \
  --target-port ${APP_PORT} \
  --ingress external \
  --registry-server ${ACR_LOGIN_SERVER} \
  --cpu ${CPU} \
  --memory ${MEMORY} \
  --min-replicas ${MIN_REPLICAS} \
  --max-replicas ${MAX_REPLICAS} \
  --query properties.configuration.ingress.fqdn \
  || az containerapp update \
       --name ${CONTAINER_APP_NAME} \
       --resource-group ${RESOURCE_GROUP} \
       --image ${ACR_LOGIN_SERVER}/${IMAGE_NAME}:${IMAGE_TAG}

# Step 8: Set environment variables (secrets)
echo "🔧 Configuring environment variables..."
echo "⚠️  Please set the following secrets manually via Azure Portal:"
echo "  - ANTHROPIC_ENDPOINT"
echo "  - ANTHROPIC_API_KEY"
echo "  - AZURE_STORAGE_CONNECTION_STRING"
echo ""
echo "Use this command to set secrets:"
echo "az containerapp secret set --name ${CONTAINER_APP_NAME} --resource-group ${RESOURCE_GROUP} --secrets key=value"

# Step 9: Get application URL
echo "✅ Deployment complete!"
APP_URL=$(az containerapp show \
  --name ${CONTAINER_APP_NAME} \
  --resource-group ${RESOURCE_GROUP} \
  --query properties.configuration.ingress.fqdn \
  --output tsv)

echo ""
echo "🌐 Application URL: https://${APP_URL}"
echo "🏥 Health check: https://${APP_URL}/health"
echo "📚 API docs: https://${APP_URL}/docs"
