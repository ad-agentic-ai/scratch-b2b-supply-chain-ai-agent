/*
  gemma.bicep
  Provisions a Gemma 4 deployment via the Azure AI Model-as-a-Service (MaaS) catalog.
  This replaces the legacy Azure OpenAI module and is model-provider agnostic — 
  no GPT/OpenAI dependency exists anywhere in this stack.

  The deployment uses the Serverless API mode, which provides a managed
  endpoint and key without requiring a dedicated compute cluster.
*/

param location string = resourceGroup().location
param projectName string
param modelName string = 'google-gemma-4'

// Azure AI Hub workspace to host the serverless deployment
resource aiProject 'Microsoft.MachineLearningServices/workspaces@2025-09-01' = {
  name: projectName
  location: location
  kind: 'Project'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    friendlyName: projectName
    description: 'B2B Voice-to-Order AI Project - Gemma 4 Inference'
  }
}

// Serverless Gemma 4 Endpoint (MaaS - pay-per-token, no dedicated GPU)
resource gemmaEndpoint 'Microsoft.MachineLearningServices/workspaces/serverlessEndpoints@2025-09-01' = {
  parent: aiProject
  name: '${projectName}-gemma'
  location: location
  sku: {
    name: 'Consumption'
  }
  properties: {
    modelSettings: {
      modelId: modelName
    }
  }
}

output gemmaEndpointUri string = gemmaEndpoint.properties.inferenceEndpoint.uri
output gemmaProjectName string = aiProject.name

// Key written to Key Vault by keyvault.bicep — not surfaced as a top-level output.
@secure()
output gemmaApiKey string = gemmaEndpoint.listKeys().primaryKey
