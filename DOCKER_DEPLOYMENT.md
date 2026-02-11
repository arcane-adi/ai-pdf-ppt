# Saarthi Market Intelligence - Docker Deployment Guide

## 📋 Overview

This guide explains how to build and deploy the LuaLaTeX PDF Generation service to Azure Container Apps using Docker.

## 🏗️ Architecture

The application is containerized using a multi-stage Docker build:

1. **Stage 1 (tex-base)**: Ubuntu 22.04 with TeX Live (LuaLaTeX) and Python 3.11
2. **Stage 2 (builder)**: Installs Python dependencies
3. **Stage 3 (runtime)**: Production-ready lightweight image

## 📦 Prerequisites

- Docker Desktop installed and running
- Azure CLI installed (`az --version`)
- Azure subscription with appropriate permissions
- Azure Container Registry created

## 🚀 Quick Start

### 1. Local Build and Test

```bash
# Build the Docker image
docker build -t saarthi-market-intel:latest .

# Run locally for testing
docker run -p 8000:8000 \
  -e ANTHROPIC_ENDPOINT="your-endpoint" \
  -e ANTHROPIC_API_KEY="your-key" \
  -e AZURE_STORAGE_CONNECTION_STRING="your-connection-string" \
  saarthi-market-intel:latest

# Test the application
curl http://localhost:8000/health
```

### 2. Deploy to Azure

#### Option A: Using Deployment Scripts (Recommended)

**For Linux/Mac:**
```bash
# Make script executable
chmod +x deploy-to-azure.sh

# Update azure-config.env.example with your values
nano azure-config.env.example

# Run deployment
./deploy-to-azure.sh
```

**For Windows (PowerShell):**
```powershell
# Update azure-config.env.example with your values
notepad azure-config.env.example

# Run deployment
.\deploy-to-azure.ps1
```

#### Option B: Manual Deployment

```bash
# 1. Login to Azure
az login

# 2. Set variables
ACR_NAME="your-registry-name"
RESOURCE_GROUP="rg-saarthi-market-intel"
LOCATION="eastus"
IMAGE_NAME="saarthi-market-intel"

# 3. Build and tag
docker build -t ${IMAGE_NAME}:latest .
docker tag ${IMAGE_NAME}:latest ${ACR_NAME}.azurecr.io/${IMAGE_NAME}:latest

# 4. Push to ACR
az acr login --name ${ACR_NAME}
docker push ${ACR_NAME}.azurecr.io/${IMAGE_NAME}:latest

# 5. Deploy to Container Apps
az containerapp create \
  --name app-saarthi-market-intel \
  --resource-group ${RESOURCE_GROUP} \
  --environment env-saarthi-market-intel \
  --image ${ACR_NAME}.azurecr.io/${IMAGE_NAME}:latest \
  --target-port 8000 \
  --ingress external \
  --cpu 2.0 \
  --memory 4Gi \
  --min-replicas 1 \
  --max-replicas 5
```

## 🔐 Environment Variables

Set these secrets in Azure Container Apps:

| Variable | Description | Required |
|----------|-------------|----------|
| `ANTHROPIC_ENDPOINT` | Azure Anthropic API endpoint | ✅ |
| `ANTHROPIC_API_KEY` | API key for Claude | ✅ |
| `ANTHROPIC_DEPLOYMENT` | Model deployment name | ✅ |
| `ANTHROPIC_VERSION` | API version | Optional |
| `AZURE_STORAGE_CONNECTION_STRING` | Azure Blob Storage connection | ✅ |
| `AZURE_STORAGE_CONTAINER_NAME` | Container name for fonts/logos | ✅ |
| `LOG_LEVEL` | Logging level (INFO/DEBUG) | Optional |

### Setting Secrets via CLI

```bash
az containerapp secret set \
  --name app-saarthi-market-intel \
  --resource-group rg-saarthi-market-intel \
  --secrets \
    anthropic-endpoint="https://your-endpoint.openai.azure.com" \
    anthropic-api-key="your-api-key" \
    azure-storage-connection="your-connection-string"

az containerapp update \
  --name app-saarthi-market-intel \
  --resource-group rg-saarthi-market-intel \
  --set-env-vars \
    ANTHROPIC_ENDPOINT=secretref:anthropic-endpoint \
    ANTHROPIC_API_KEY=secretref:anthropic-api-key \
    AZURE_STORAGE_CONNECTION_STRING=secretref:azure-storage-connection
```

## 🧪 Testing

### Health Check
```bash
curl https://your-app-url.azurecontainerapps.io/health
```

### API Documentation
```
https://your-app-url.azurecontainerapps.io/docs
```

### Test PDF Generation
```bash
curl -X POST "https://your-app-url.azurecontainerapps.io/buildprompt" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Create a market analysis report"}'
```

## 📊 Resource Configuration

The default configuration allocates:

- **CPU**: 2.0 cores
- **Memory**: 4 GiB
- **Min Replicas**: 1
- **Max Replicas**: 5

Adjust these values in `azure-config.env.example` based on your workload.

## 🐛 Troubleshooting

### Build Issues

**Problem**: Docker build fails
```bash
# Clean build cache
docker builder prune -a

# Rebuild without cache
docker build --no-cache -t saarthi-market-intel:latest .
```

**Problem**: TeX Live installation timeout
```bash
# The Dockerfile uses texlive-full which is ~6GB
# Consider using texlive-base + specific packages for faster builds
```

### Runtime Issues

**Problem**: Container fails to start
```bash
# Check logs
az containerapp logs show \
  --name app-saarthi-market-intel \
  --resource-group rg-saarthi-market-intel \
  --follow
```

**Problem**: LuaLaTeX compilation errors
```bash
# Verify TeX Live installation in container
docker run -it saarthi-market-intel:latest lualatex --version

# Check font files
docker run -it saarthi-market-intel:latest ls -la /app/fonts/
```

## 🔄 Updating the Application

```bash
# 1. Build new version
docker build -t saarthi-market-intel:v2 .

# 2. Tag and push
docker tag saarthi-market-intel:v2 ${ACR_NAME}.azurecr.io/saarthi-market-intel:v2
docker push ${ACR_NAME}.azurecr.io/saarthi-market-intel:v2

# 3. Update Container App
az containerapp update \
  --name app-saarthi-market-intel \
  --resource-group rg-saarthi-market-intel \
  --image ${ACR_NAME}.azurecr.io/saarthi-market-intel:v2
```

## 🔒 Security Best Practices

1. **Use managed identity** for Azure services instead of connection strings
2. **Enable HTTPS only** ingress
3. **Restrict ingress** to specific IPs if possible
4. **Rotate secrets** regularly
5. **Use Azure Key Vault** for sensitive configuration

## 📈 Monitoring

Enable Azure Monitor for Container Apps:

```bash
az containerapp logs enable \
  --name app-saarthi-market-intel \
  --resource-group rg-saarthi-market-intel \
  --workspace-name your-log-analytics-workspace
```

## 💰 Cost Optimization

1. **Scale to zero**: Set `min-replicas=0` for dev/test environments
2. **Right-size resources**: Monitor CPU/memory usage and adjust
3. **Use spot instances**: For non-production workloads
4. **Implement caching**: Reduce API calls to Claude

## 📚 Additional Resources

- [Azure Container Apps Documentation](https://learn.microsoft.com/azure/container-apps/)
- [LuaLaTeX Documentation](https://www.luatex.org/)
- [FastAPI Deployment Best Practices](https://fastapi.tiangolo.com/deployment/)

## 🆘 Support

For issues or questions:
1. Check application logs in Azure Portal
2. Review Dockerfile configuration
3. Verify environment variables are set correctly
4. Contact DevOps team
