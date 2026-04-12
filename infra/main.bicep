/*
  main.bicep
  Root orchestrator for the B2B Voice-to-Order AI Agent infrastructure.

  Provisions (in order):
  1. Azure Container Registry                      (acr.bicep)
  2. PostgreSQL 18 Flexible Server                 (postgres.bicep)
  3. Gemma 4 Azure AI MaaS endpoint                (gemma.bicep)
  4. Azure AI Speech STT service                   (speech.bicep)
  5. Key Vault — RBAC mode                         (keyvault.bicep)
  6. Container Apps — agent-api, mcp-server, tts-server  (containerapp.bicep)
  7. RBAC — "Key Vault Secrets User" granted to agent-api and mcp-server MIs

  Security posture:
  ✅  dbPassword is the only secret passed at deploy time (needed to provision PG)
  ✅  All other secrets computed from provisioned resources via listKeys()
  ✅  No secrets in Container App environment variables or ARM outputs
  ✅  Secrets stored exclusively in Key Vault
  ✅  Container Apps access KV via System-Assigned Managed Identity
  ✅  PYTHONPATH baked into the image (Dockerfile ENV) — not in Bicep
*/

@maxLength(10)
param prefix string = 'b2bagent'
param location string = resourceGroup().location

// ── Provisioning-only credentials ───────────────────────────────────────────
// dbPassword is the only secret passed at deploy time.
// All other secrets are retrieved via listKeys() from provisioned resources
// (gemma.bicep, speech.bicep) and written to Key Vault — never on the CLI.

@secure()
param dbPassword string

// ── Inference config ─────────────────────────────────────────────────────────

param azureWhisperModel string = 'whisper'
param ttsVoice string = 'alloy'

// ── Container image ───────────────────────────────────────────────────────────
// Both agent-api and mcp-server are built from the same repo image.
// After first docker build, push to ACR: az acr build -r <acr-name> -t b2bagent-api:latest .
// Image URI will be constructed from ACR outputs as: <acrLoginServer>/b2bagent-api:latest
param agentImage string = ''

// ── Derived resource names ───────────────────────────────────────────────────

var pgServerName     = '${prefix}-psql-${uniqueString(resourceGroup().id)}'
var aiProjectName    = '${prefix}-ai-${uniqueString(resourceGroup().id)}'
var speechServiceName = '${prefix}-stt-${uniqueString(resourceGroup().id)}'
var acrName          = '${prefix}acr${uniqueString(resourceGroup().id)}'
var kvName           = '${prefix}-kv-${uniqueString(resourceGroup().id)}'
var envName       = '${prefix}-env'
var agentApiName  = '${prefix}-api'
var mcpServerName = '${prefix}-mcp'
var ttsServerName = '${prefix}-tts'

// Built from @secure() params — never appears in plain-text output
var dbConnectionString = 'postgresql+psycopg://agentadmin:${dbPassword}@${postgres.outputs.serverFQDN}:5432/${postgres.outputs.databaseName}'

// ── Built-in role GUID: "Key Vault Secrets User" ────────────────────────────
var kvSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'

// ---------------------------------------------------------------------------
// 1. Azure Container Registry — pull images from here at Container App runtime
// ---------------------------------------------------------------------------

module acr 'acr.bicep' = {
  name: 'acrDeployment'
  params: {
    acrName: acrName
    location: location
  }
}

// ---------------------------------------------------------------------------
// 2. PostgreSQL 18
// ---------------------------------------------------------------------------

module postgres 'postgres.bicep' = {
  name: 'postgresDeployment'
  params: {
    serverName: pgServerName
    location: location
    administratorLogin: 'agentadmin'
    administratorLoginPassword: dbPassword
  }
}

// ---------------------------------------------------------------------------
// 3. Gemma 4 via Azure AI Model-as-a-Service
// ---------------------------------------------------------------------------

module gemma 'gemma.bicep' = {
  name: 'gemmaDeployment'
  params: {
    projectName: aiProjectName
    location: location
  }
}

// ---------------------------------------------------------------------------
// 4. Azure AI Speech STT service
// ---------------------------------------------------------------------------

module speech 'speech.bicep' = {
  name: 'speechDeployment'
  params: {
    speechServiceName: speechServiceName
    location: location
  }
}

// ---------------------------------------------------------------------------
// 5. Key Vault — all secrets written from provisioned resource outputs
// ---------------------------------------------------------------------------

module keyvault 'keyvault.bicep' = {
  name: 'keyVaultDeployment'
  params: {
    vaultName: kvName
    location: location
    dbConnectionString: dbConnectionString
    gemmaApiKey: gemma.outputs.gemmaApiKey
    gemmaEndpointUri: gemma.outputs.gemmaEndpointUri
    speechApiKey: speech.outputs.speechApiKey
    speechEndpoint: speech.outputs.speechEndpoint
  }
}

// ---------------------------------------------------------------------------
// 6. Container Apps — all sensitive config resolved from KV at runtime
// ---------------------------------------------------------------------------

module containerApp 'containerapp.bicep' = {
  name: 'containerAppDeployment'
  params: {
    environmentName: envName
    agentApiAppName: agentApiName
    mcpServerAppName: mcpServerName
    ttsServerAppName: ttsServerName
    location: location
    agentImage: empty(agentImage) ? '${acr.outputs.loginServer}/b2bagent-api:latest' : agentImage
    azureWhisperModel: azureWhisperModel
    ttsVoice: ttsVoice
    dbSecretUri: keyvault.outputs.dbSecretUri
    gemmaSecretUri: keyvault.outputs.gemmaSecretUri
    gemmaEndpointSecretUri: keyvault.outputs.gemmaEndpointSecretUri
    whisperSecretUri: keyvault.outputs.whisperSecretUri
    whisperEndpointSecretUri: keyvault.outputs.whisperEndpointSecretUri
  }
}

// ---------------------------------------------------------------------------
// 7. RBAC — grant "Key Vault Secrets User" to agent-api and mcp-server MIs
//    tts-server needs no KV access (no secrets)
// ---------------------------------------------------------------------------

module kvRoleMcp 'roleassignment.bicep' = {
  name: 'kvRoleMcpServer'
  scope: resourceGroup()
  params: {
    principalId: containerApp.outputs.mcpServerPrincipalId
    roleDefinitionId: kvSecretsUserRoleId
  }
}


module kvRoleApi 'roleassignment.bicep' = {
  name: 'kvRoleAgentApi'
  scope: resourceGroup()
  params: {
    principalId: containerApp.outputs.agentApiPrincipalId
    roleDefinitionId: kvSecretsUserRoleId
  }
}


// ---------------------------------------------------------------------------
// Outputs
// ---------------------------------------------------------------------------

// ── Public endpoint ──────────────────────────────────────────────────────────
output appUrl string = 'https://${containerApp.outputs.fqdn}'

// ── Container image (echo back for confirmation + re-deploy scripts) ─────────
output agentImage string = agentImage

// ── Internal service URLs ─────────────────────────────────────────────────────
output mcpToolsUrl string = 'http://${containerApp.outputs.mcpFqdn}/mcp/'
output ttsBaseUrl string = 'http://${containerApp.outputs.ttsFqdn}/v1'

// ── Non-sensitive config ──────────────────────────────────────────────────────
output azureWhisperModel string = azureWhisperModel
output ttsVoice string = ttsVoice

// ── Inference endpoints (informational — secrets are in KV, not here) ────────
output azureGemmaEndpoint string = gemma.outputs.gemmaEndpointUri
output azureWhisperEndpoint string = speech.outputs.speechEndpoint

// ── Infrastructure ────────────────────────────────────────────────────────────
output acrLoginServer string = acr.outputs.loginServer
output acrName string = acr.outputs.registryName
output postgresHost string = postgres.outputs.serverFQDN
output keyVaultUri string = keyvault.outputs.vaultUri
output keyVaultName string = keyvault.outputs.vaultName
