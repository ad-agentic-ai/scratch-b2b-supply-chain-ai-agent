/*
  containerapp.bicep
  Deploys the B2B Voice-to-Order microservices as Azure Container Apps:
  - mcp-server   (MCP Tool Registry,  port 8002, internal ingress)
  - tts-server   (piper TTS sidecar,  port 8000, internal ingress)
  - agent-api    (FastAPI Gateway,    port 8000, external ingress)

  Credential strategy:
  ┌──────────────────────────────┬─────────────┬──────────────────────────┐
  │  Secret                      │ Stored In   │ Accessed Via             │
  ├──────────────────────────────┼─────────────┼──────────────────────────┤
  │  DB connection string        │ Key Vault   │ KV secret ref (MI)       │
  │  Gemma API key               │ Key Vault   │ KV secret ref (MI)       │
  │  Gemma inference endpoint    │ Key Vault   │ KV secret ref (MI)       │
  │  Azure Whisper API key       │ Key Vault   │ KV secret ref (MI)       │
  │  Azure Whisper STT endpoint  │ Key Vault   │ KV secret ref (MI)       │
  └──────────────────────────────┴─────────────┴──────────────────────────┘
  All Container Apps carry SystemAssigned Managed Identity.
  No plaintext credentials or endpoints exist anywhere in this template.
*/

param location string = resourceGroup().location
param environmentName string
param agentApiAppName string
param mcpServerAppName string
param ttsServerAppName string
param azureWhisperModel string = 'whisper'    // model slug on the managed endpoint (not sensitive)

// Built image pushed to your ACR — both agent-api and mcp-server share the same image
param agentImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

// Key Vault secret URIs — Azure resolves these at runtime via Managed Identity
// https://<vault>.vault.azure.net/secrets/<name>
param dbSecretUri string
param gemmaSecretUri string
param gemmaEndpointSecretUri string
param whisperSecretUri string
param whisperEndpointSecretUri string

param ttsVoice string = 'alloy'

// Override after first deploy if the auto-assigned internal FQDN needs to be pinned
param mcpInternalBaseUrl string = ''

// ---------------------------------------------------------------------------
// Log Analytics + Container Apps Environment
// ---------------------------------------------------------------------------

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2025-07-01' = {
  name: '${environmentName}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource containerAppEnv 'Microsoft.App/managedEnvironments@2025-01-01' = {
  name: environmentName
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

// ---------------------------------------------------------------------------
// MCP Tool Server (internal — not reachable from the public internet)
// ---------------------------------------------------------------------------

resource mcpServerApp 'Microsoft.App/containerApps@2025-10-02-preview' = {
  name: mcpServerAppName
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: containerAppEnv.id
    configuration: {
      ingress: {
        external: false
        targetPort: 8002
        transport: 'http'
      }
      secrets: [
        {
          name: 'db-connection-string'
          keyVaultUrl: dbSecretUri
          identity: 'system'
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'mcp-server'
          image: agentImage
          resources: {
            cpu: json('0.5')
            memory: '1.0Gi'
          }
          env: [
            {
              name: 'DATABASE_URL'
              secretRef: 'db-connection-string'
            }
            // PYTHONPATH is baked into the image via ENV in the Dockerfile
          ]
          command: ['uvicorn', 'app.mcp_server:app', '--host', '0.0.0.0', '--port', '8002']
        }
      ]
      scale: {
        minReplicas: 1     // keep warm — agent-api blocks on this at startup
        maxReplicas: 3
      }
    }
  }
}

var mcpFqdn = mcpServerApp.properties.configuration.ingress.fqdn
var resolvedMcpUrl = empty(mcpInternalBaseUrl) ? 'http://${mcpFqdn}/mcp/' : mcpInternalBaseUrl

// ---------------------------------------------------------------------------
// TTS Server (internal — piper voices, OpenAI-compatible, fully local)
// ---------------------------------------------------------------------------

resource ttsServerApp 'Microsoft.App/containerApps@2025-10-02-preview' = {
  name: ttsServerAppName
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: containerAppEnv.id
    configuration: {
      ingress: {
        external: false
        targetPort: 8000
        transport: 'http'
      }
    }
    template: {
      containers: [
        {
          name: 'tts-server'
          image: 'ghcr.io/matatonic/openedai-speech'
          resources: {
            cpu: json('0.5')
            memory: '1.0Gi'
          }
          env: [
            {
              name: 'EXTRA_ARGS'
              value: '--xtts_device none'    // piper-only mode, no 2 GB xtts model download
            }
            {
              name: 'TTS_HOME'
              value: '/app/voices'
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1     // keep warm so first TTS call doesn't cold-start
        maxReplicas: 2
      }
    }
  }
}

var ttsFqdn = ttsServerApp.properties.configuration.ingress.fqdn

// ---------------------------------------------------------------------------
// API Gateway (external — public HTTPS ingress)
// ---------------------------------------------------------------------------

resource agentApiApp 'Microsoft.App/containerApps@2025-10-02-preview' = {
  name: agentApiAppName
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: containerAppEnv.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8000
        transport: 'http'
      }
      secrets: [
        {
          name: 'gemma-api-key'
          keyVaultUrl: gemmaSecretUri
          identity: 'system'
        }
        {
          name: 'gemma-endpoint'
          keyVaultUrl: gemmaEndpointSecretUri
          identity: 'system'
        }
        {
          name: 'whisper-api-key'
          keyVaultUrl: whisperSecretUri
          identity: 'system'
        }
        {
          name: 'whisper-endpoint'
          keyVaultUrl: whisperEndpointSecretUri
          identity: 'system'
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'agent-api'
          image: agentImage
          resources: {
            cpu: json('1.0')
            memory: '2.0Gi'
          }
          env: [
            // Provider — always 'azure' in the cloud deployment
            { name: 'MODEL_PROVIDER',          value: 'azure' }
            // Gemma 4 MaaS — key and endpoint both sourced from Key Vault
            { name: 'AZURE_GEMMA_ENDPOINT',    secretRef: 'gemma-endpoint' }
            { name: 'AZURE_GEMMA_KEY',         secretRef: 'gemma-api-key' }
            // MCP Tool Registry (Streamable HTTP, internal)
            { name: 'MCP_TOOLS_URL',           value: resolvedMcpUrl }
            // Azure AI Speech STT — key and endpoint both sourced from Key Vault
            { name: 'AZURE_WHISPER_ENDPOINT',  secretRef: 'whisper-endpoint' }
            { name: 'AZURE_WHISPER_KEY',       secretRef: 'whisper-api-key' }
            { name: 'AZURE_WHISPER_MODEL',     value: azureWhisperModel }
            // TTS sidecar (piper, internal)
            { name: 'TTS_BASE_URL',            value: 'http://${ttsFqdn}/v1' }
            { name: 'TTS_VOICE',               value: ttsVoice }
          ]
          command: ['uvicorn', 'app.server:app', '--host', '0.0.0.0', '--port', '8000']
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 5
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Outputs — consumed by main.bicep for RBAC role assignments
// ---------------------------------------------------------------------------

output agentApiPrincipalId string = agentApiApp.identity.principalId
output mcpServerPrincipalId string = mcpServerApp.identity.principalId
output ttsServerPrincipalId string = ttsServerApp.identity.principalId
output fqdn string = agentApiApp.properties.configuration.ingress.fqdn
output mcpFqdn string = mcpFqdn
output ttsFqdn string = ttsFqdn
