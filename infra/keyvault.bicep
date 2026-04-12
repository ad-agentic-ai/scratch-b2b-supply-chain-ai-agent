/*
  keyvault.bicep
  Provisions an Azure Key Vault (RBAC mode) and writes all five secrets at
  deploy time. Every value is computed from other provisioned resources — no
  secret is ever passed as a CLI parameter.

  Secrets written:
    - db-connection-string   built from dbPassword + PostgreSQL FQDN
    - gemma-api-key          from gemma.bicep listKeys()
    - gemma-endpoint         from gemma.bicep inferenceEndpoint.uri
    - whisper-api-key        from speech.bicep listKeys()
    - whisper-endpoint       from speech.bicep properties.endpoint

  Access is granted via "Key Vault Secrets User" RBAC role assigned to the
  System-Assigned Managed Identities of the Container Apps (see main.bicep).
*/

param location string = resourceGroup().location
param vaultName string

@secure()
param dbConnectionString string

@secure()
param gemmaApiKey string

param gemmaEndpointUri string

@secure()
param speechApiKey string

param speechEndpoint string

// ---------------------------------------------------------------------------
// Key Vault (RBAC mode — no legacy access policies)
// ---------------------------------------------------------------------------

resource keyVault 'Microsoft.KeyVault/vaults@2025-05-01' = {
  name: vaultName
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    enablePurgeProtection: false    // set true for production workloads
  }
}

// ---------------------------------------------------------------------------
// Secrets
// ---------------------------------------------------------------------------

resource dbSecretResource 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = {
  parent: keyVault
  name: 'db-connection-string'
  properties: { value: dbConnectionString }
}

resource gemmaKeySecret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = {
  parent: keyVault
  name: 'gemma-api-key'
  properties: { value: gemmaApiKey }
}

resource gemmaEndpointSecret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = {
  parent: keyVault
  name: 'gemma-endpoint'
  properties: { value: gemmaEndpointUri }
}

resource whisperKeySecret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = {
  parent: keyVault
  name: 'whisper-api-key'
  properties: { value: speechApiKey }
}

resource whisperEndpointSecret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = {
  parent: keyVault
  name: 'whisper-endpoint'
  properties: { value: speechEndpoint }
}

// ---------------------------------------------------------------------------
// Outputs — secret URIs consumed by containerapp.bicep
// ---------------------------------------------------------------------------

output vaultUri string = keyVault.properties.vaultUri
output vaultName string = keyVault.name
output dbSecretUri string             = '${keyVault.properties.vaultUri}secrets/db-connection-string'
output gemmaSecretUri string          = '${keyVault.properties.vaultUri}secrets/gemma-api-key'
output gemmaEndpointSecretUri string  = '${keyVault.properties.vaultUri}secrets/gemma-endpoint'
output whisperSecretUri string        = '${keyVault.properties.vaultUri}secrets/whisper-api-key'
output whisperEndpointSecretUri string = '${keyVault.properties.vaultUri}secrets/whisper-endpoint'
