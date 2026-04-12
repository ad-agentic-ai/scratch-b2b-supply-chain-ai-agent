/*
  roleassignment.bicep
  Generic helper that assigns a single built-in Azure RBAC role to a principal
  on a given resource scope.

  Usage:
    module ra 'roleassignment.bicep' = {
      name: 'uniqueDeploymentName'
      scope: targetResource
      params: {
        principalId: managedIdentity.principalId
        roleDefinitionId: '<built-in-role-GUID>'
      }
    }

  Common role GUIDs:
    Key Vault Secrets User        : 4633458b-17de-408a-b874-0445c86b69e6
    Key Vault Secrets Officer     : b86a8fe4-44ce-4948-aee5-eccb2c155cd7
    PostgreSQL Flexible Server    : (use Entra auth, not an ARM role)
*/

param principalId string

@description('Built-in role definition GUID (without /providers/Microsoft.Authorization/roleDefinitions/ prefix)')
param roleDefinitionId string

@description('Principal type: ServicePrincipal (Managed Identity), User, or Group')
@allowed(['ServicePrincipal', 'User', 'Group'])
param principalType string = 'ServicePrincipal'

// Unique deterministic name so re-runs are idempotent
resource roleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, principalId, roleDefinitionId)
  properties: {
    principalId: principalId
    principalType: principalType
    // Fully-qualified built-in role
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitionId)
  }
}
