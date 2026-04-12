/*
  acr.bicep
  Provisions an Azure Container Registry (ACR) for storing the B2B Voice-to-Order
  agent Docker images. The registry is configured with admin credentials enabled
  so that CI/CD pipelines and local `az acr build` commands can push images without
  additional authentication setup.

  Images pushed here are pulled by Container Apps at runtime via image URI.

  Example usage:
    az acr build --registry <acrName> --image b2b-agent:latest .
    az acr build --registry <acrName> --image b2b-agent:dev .
*/

param location string = resourceGroup().location
param acrName string

// Azure Container Registry (Standard SKU — sufficient for this scale)
resource acr 'Microsoft.ContainerRegistry/registries@2025-11-01' = {
  name: acrName
  location: location
  sku: {
    name: 'Standard'
  }
  properties: {
    adminUserEnabled: true
    publicNetworkAccess: 'Enabled'
    policies: {
      quarantinePolicy: {
        status: 'disabled'
      }
      trustPolicy: {
        type: 'Notary'
        status: 'disabled'
      }
      retentionPolicy: {
        days: 30
        status: 'enabled'
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Outputs
// ---------------------------------------------------------------------------

// Login server for image URI — used by Container Apps to pull images.
// Format: <acrName>.azurecr.io
output loginServer string = acr.properties.loginServer

// Registry name for use in `az acr build` commands.
output registryName string = acr.name

// Admin username and password for manual docker login or CI/CD pipelines.
// Non-production deployments can use these directly; production should use
// Managed Identity or Service Principal for better security.
output adminUsername string = acr.listCredentials().username

@secure()
output adminPassword string = acr.listCredentials().passwords[0].value
