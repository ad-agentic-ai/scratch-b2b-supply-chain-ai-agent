/*
  postgres.bicep
  Provisions Azure Database for PostgreSQL Flexible Server (version 18).

  Authentication:
  - Local admin account (for initial provisioning / migrations)
  - Microsoft Entra (Azure AD) authentication ENABLED
    → Container Apps authenticate via their System-Assigned Managed Identity
      without ever needing a password in the connection string.

  Connection string format for Managed Identity (Python / psycopg3):
    host=<FQDN> port=5432 dbname=supply_chain_db user=<MI-client-id> sslmode=require
    token obtained via: azure.identity.ManagedIdentityCredential
*/

param location string = resourceGroup().location
param serverName string
param administratorLogin string

@secure()
param administratorLoginPassword string

// ---------------------------------------------------------------------------
// PostgreSQL 18 Flexible Server
// ---------------------------------------------------------------------------

resource pgServer 'Microsoft.DBforPostgreSQL/flexibleServers@2025-08-01' = {
  name: serverName
  location: location
  sku: {
    name: 'Standard_B1ms'
    tier: 'Burstable'
  }
  properties: {
    version: '18'
    administratorLogin: administratorLogin
    administratorLoginPassword: administratorLoginPassword
    authConfig: {
      // Enable both local admin AND Microsoft Entra auth (Managed Identity)
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Enabled'
    }
    storage: {
      storageSizeGB: 32
    }
    backup: {
      backupRetentionDays: 7
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
  }
}

// Allow all Azure-internal IPs so Container Apps can reach the DB (no VNet peering required)
resource pgFirewall 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2025-08-01' = {
  parent: pgServer
  name: 'AllowAzureServices'
  properties: {
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

resource supplyChainDb 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2025-08-01' = {
  parent: pgServer
  name: 'supply_chain_db'
  properties: {
    charset: 'UTF8'
    collation: 'en_US.utf8'
  }
}

// ---------------------------------------------------------------------------
// Outputs
// ---------------------------------------------------------------------------

output serverFQDN string = pgServer.properties.fullyQualifiedDomainName
output databaseName string = supplyChainDb.name
output serverId string = pgServer.id
