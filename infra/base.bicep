// Recursos permanentes y permisos. Lo despliega UNA VEZ una persona con rol Owner (scripts/preparar.sh).
// GitHub Actions no puede asignar roles: solo despliega infra/apps.bicep.
targetScope = 'resourceGroup'

@allowed(['lab', 'prod'])
param entorno string
param location string = resourceGroup().location
@description('propietario/repositorio de GitHub que podrá desplegar')
param repositorio string
param modelo string = 'gpt-5-mini'
param versionModelo string = '2025-08-07'
@description('Miles de tokens por minuto. No es un coste fijo.')
param capacidadModelo int = 500
param etiquetas object = {}

var sufijo = take(uniqueString(resourceGroup().id), 8)
var tags = union({ aplicacion: 'observatorio-tecnologico', entorno: entorno }, etiquetas)

var roles = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  acrPush: '8311e382-0749-4cb8-b61a-304f252e45ec'
  contributor: 'b24988ac-6180-42a0-ab88-20f7382dd24c'
  blobDatos: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  secretosLeer: '4633458b-17de-408a-b874-0445c86b69e6'
  secretosEscribir: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  openaiUsuario: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
}

resource idJob 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-observatorio-job-${entorno}'
  location: location
  tags: tags
}

resource idPanel 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-observatorio-panel-${entorno}'
  location: location
  tags: tags
}

// Identidad administrada en vez de App Registration, que los invitados del tenant no pueden crear.
resource idGithub 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-observatorio-github-${entorno}'
  location: location
  tags: tags

  resource federada 'federatedIdentityCredentials' = {
    name: 'github'
    properties: {
      issuer: 'https://token.actions.githubusercontent.com'
      subject: 'repo:${repositorio}:environment:${entorno}'
      audiences: ['api://AzureADTokenExchange']
    }
  }
}

resource registros 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-observatorio-${sufijo}'
  location: location
  tags: tags
  properties: { sku: { name: 'PerGB2018' }, retentionInDays: entorno == 'prod' ? 90 : 30 }
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'acrobs${sufijo}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'stobs${sufijo}'
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }

  resource blobs 'blobServices' = {
    name: 'default'
    properties: { deleteRetentionPolicy: { enabled: true, days: 14 } }

    resource contenedor 'containers' = {
      name: 'observatorio'
    }
  }
}

resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-11-15' = {
  name: 'cosmos-observatorio-${sufijo}'
  location: location
  tags: tags
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    capabilities: [{ name: 'EnableServerless' }]
    locations: [{ locationName: location, failoverPriority: 0 }]
    disableLocalAuth: true
    minimalTlsVersion: 'Tls12'
    backupPolicy: { type: 'Continuous', continuousModeProperties: { tier: 'Continuous7Days' } }
  }

  resource bd 'sqlDatabases' = {
    name: 'observatorio'
    properties: { resource: { id: 'observatorio' } }

    resource documentos 'containers' = {
      name: 'documentos'
      properties: {
        resource: {
          id: 'documentos'
          partitionKey: { paths: ['/clase'], kind: 'Hash' }
          // Solo se consulta por clave o por partición: indexar el resto sería pagar de más.
          indexingPolicy: { includedPaths: [{ path: '/clase/?' }], excludedPaths: [{ path: '/*' }] }
        }
      }
    }
  }

  resource datosJob 'sqlRoleAssignments' = {
    name: guid(cosmos.id, idJob.id)
    properties: {
      principalId: idJob.properties.principalId
      roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
      scope: cosmos.id
    }
  }

  resource datosPanel 'sqlRoleAssignments' = {
    name: guid(cosmos.id, idPanel.id)
    properties: {
      principalId: idPanel.properties.principalId
      roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
      scope: cosmos.id
    }
  }
}

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-obs-${sufijo}'
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    enablePurgeProtection: true
  }
}

resource foundry 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: 'ai-observatorio-${sufijo}'
  location: location
  tags: tags
  kind: 'AIServices'
  sku: { name: 'S0' }
  properties: { customSubDomainName: 'ai-observatorio-${sufijo}', disableLocalAuth: true, publicNetworkAccess: 'Enabled' }

  resource despliegue 'deployments' = {
    name: modelo
    sku: { name: 'GlobalStandard', capacity: capacidadModelo }
    properties: { model: { format: 'OpenAI', name: modelo, version: versionModelo } }
  }
}

// ---------- Permisos ----------

resource acrPullJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, idJob.id, roles.acrPull)
  properties: {
    principalId: idJob.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
  }
}

resource acrPullPanel 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, idPanel.id, roles.acrPull)
  properties: {
    principalId: idPanel.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
  }
}

resource blobJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, idJob.id, roles.blobDatos)
  properties: {
    principalId: idJob.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDatos)
  }
}

resource blobPanel 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, idPanel.id, roles.blobDatos)
  properties: {
    principalId: idPanel.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDatos)
  }
}

resource openaiJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: foundry
  name: guid(foundry.id, idJob.id, roles.openaiUsuario)
  properties: {
    principalId: idJob.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openaiUsuario)
  }
}

resource openaiPanel 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: foundry
  name: guid(foundry.id, idPanel.id, roles.openaiUsuario)
  properties: {
    principalId: idPanel.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openaiUsuario)
  }
}

// Solo el job lee secretos: el panel, expuesto a Internet, no puede.
resource secretosJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: kv
  name: guid(kv.id, idJob.id, roles.secretosLeer)
  properties: {
    principalId: idJob.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.secretosLeer)
  }
}

resource secretosPersona 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: kv
  name: guid(kv.id, deployer().objectId, roles.secretosEscribir)
  properties: {
    principalId: deployer().objectId
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.secretosEscribir)
  }
}

resource githubDespliega 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, idGithub.id, roles.contributor)
  properties: {
    principalId: idGithub.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.contributor)
  }
}

resource githubPublica 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, idGithub.id, roles.acrPush)
  properties: {
    principalId: idGithub.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPush)
  }
}

// Permiso mínimo para el botón «Ejecutar ahora» del panel.
resource lanzarJobs 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(resourceGroup().id, 'observatorio-lanzar-jobs')
  properties: {
    roleName: 'Observatorio: lanzar jobs (${sufijo})'
    description: 'Iniciar los jobs del Observatorio y ver su estado'
    type: 'CustomRole'
    assignableScopes: [resourceGroup().id]
    permissions: [
      { actions: ['Microsoft.App/jobs/start/action', 'Microsoft.App/jobs/read', 'Microsoft.App/jobs/execution/read'] }
    ]
  }
}

resource panelLanza 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, idPanel.id, 'lanzar-jobs')
  properties: {
    principalId: idPanel.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: lanzarJobs.id
  }
}

output keyVault string = kv.name
output githubClientId string = idGithub.properties.clientId
output acr string = acr.name
