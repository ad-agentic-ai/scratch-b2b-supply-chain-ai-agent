/*
  speech.bicep
  Provisions an Azure AI Speech (Cognitive Services) resource for Whisper STT.

  The resource exposes an OpenAI-compatible transcription endpoint:
    POST https://<name>.cognitiveservices.azure.com/openai/deployments/whisper/audio/transcriptions

  The API key is retrieved via listKeys() at deploy time and written to Key Vault
  by keyvault.bicep — it never appears as a CLI parameter or plain-text output.
*/

param location string = resourceGroup().location
param speechServiceName string

resource speechService 'Microsoft.CognitiveServices/accounts@2025-12-01' = {
  name: speechServiceName
  location: location
  kind: 'SpeechServices'
  sku: {
    name: 'S0'
  }
  properties: {
    customSubDomainName: speechServiceName
    publicNetworkAccess: 'Enabled'
  }
}

// ---------------------------------------------------------------------------
// Outputs
// ---------------------------------------------------------------------------

// Endpoint consumed as AZURE_WHISPER_ENDPOINT by agent-api.
// Format: https://<name>.cognitiveservices.azure.com/
output speechEndpoint string = speechService.properties.endpoint

// Key written to Key Vault by keyvault.bicep — not surfaced as a top-level output.
@secure()
output speechApiKey string = speechService.listKeys().key1
