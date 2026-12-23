// Contenedores, panel y alertas. Lo despliega GitHub Actions en cada cambio.
targetScope = 'resourceGroup'

@allowed(['lab', 'prod'])
param entorno string
param location string = resourceGroup().location
@description('Static Web Apps no existe en todas las regiones')
param locationPanel string = 'westeurope'
@description('Etiqueta de las imágenes publicadas en el registro')
param version string
param modelo string = 'gpt-5-mini'
param modeloJev string = 'jev-1.14.0'
@description('UTC. Lunes.')
param cronCompleto string = '13 5 * * 1'
@description('UTC. Martes a sábado.')
param cronDiario string = '13 5 * * 2-6'
@description('true si existe el secreto webhook-avisos en Key Vault')
param conWebhook bool = false
@description('Vacío = sin alertas de fallo')
param correoAlertas string = ''

var sufijo = take(uniqueString(resourceGroup().id), 8)
var tags = { aplicacion: 'observatorio-tecnologico', entorno: entorno }

resource idJob 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'id-observatorio-job-${entorno}'
}
resource idPanel 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'id-observatorio-panel-${entorno}'
}
resource registros 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: 'log-observatorio-${sufijo}'
}
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = { name: 'acrobs${sufijo}' }
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = { name: 'stobs${sufijo}' }
resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-11-15' existing = { name: 'cosmos-observatorio-${sufijo}' }
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = { name: 'kv-obs-${sufijo}' }
resource foundry 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = { name: 'ai-observatorio-${sufijo}' }

resource swa 'Microsoft.Web/staticSites@2023-12-01' = {
  name: 'swa-observatorio-${sufijo}'
  location: locationPanel
  tags: tags
  sku: { name: 'Standard', tier: 'Standard' }
  properties: { allowConfigFileUpdates: true, stagingEnvironmentPolicy: 'Disabled' }
}

resource entornoApps 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-observatorio-${sufijo}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: registros.properties.customerId
        sharedKey: registros.listKeys().primarySharedKey
      }
    }
  }
}

var comunes = [
  { name: 'ENTORNO', value: entorno }
  { name: 'AZURE_OPENAI_ENDPOINT', value: 'https://${foundry.name}.openai.azure.com' }
  { name: 'MODELO_LLM', value: modelo }
  { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
  { name: 'STORAGE_URL', value: storage.properties.primaryEndpoints.blob }
  { name: 'URL_PANEL', value: 'https://${swa.properties.defaultHostname}' }
]

var secretos = concat(
  [{ name: 'typesafe', keyVaultUrl: '${kv.properties.vaultUri}secrets/typesafe-api-key', identity: idJob.id }],
  conWebhook
    ? [{ name: 'webhook', keyVaultUrl: '${kv.properties.vaultUri}secrets/webhook-avisos', identity: idJob.id }]
    : []
)

var modos = [
  { nombre: 'diario', cron: cronDiario }
  { nombre: 'completo', cron: cronCompleto }
]

resource jobs 'Microsoft.App/jobs@2024-03-01' = [
  for m in modos: {
    name: 'job-observatorio-${m.nombre}'
    location: location
    tags: tags
    identity: { type: 'UserAssigned', userAssignedIdentities: { '${idJob.id}': {} } }
    properties: {
      environmentId: entornoApps.id
      configuration: {
        triggerType: 'Schedule'
        scheduleTriggerConfig: { cronExpression: m.cron, parallelism: 1, replicaCompletionCount: 1 }
        // Menos que la caducidad del cerrojo (4 h), para que nunca haya dos a la vez.
        replicaTimeout: 10800
        replicaRetryLimit: 0
        registries: [{ server: acr.properties.loginServer, identity: idJob.id }]
        secrets: secretos
      }
      template: {
        containers: [
          {
            name: 'observatorio'
            image: '${acr.properties.loginServer}/observatorio-job:${version}'
            args: ['ejecutar', '--modo', m.nombre]
            resources: { cpu: json('2.0'), memory: '4Gi' }
            env: concat(
              comunes,
              [
                { name: 'AZURE_CLIENT_ID', value: idJob.properties.clientId }
                { name: 'MODELO_JEV', value: modeloJev }
                { name: 'TYPESAFE_API_KEY', secretRef: 'typesafe' }
              ],
              conWebhook ? [{ name: 'WEBHOOK_AVISOS', secretRef: 'webhook' }] : []
            )
          }
        ]
      }
    }
  }
]

resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-observatorio-panel'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${idPanel.id}': {} } }
  properties: {
    environmentId: entornoApps.id
    configuration: {
      // Externa porque Static Web Apps lo exige. El vínculo de abajo hace que solo acepte su tráfico.
      ingress: { external: true, targetPort: 8000, transport: 'http', allowInsecure: false }
      registries: [{ server: acr.properties.loginServer, identity: idPanel.id }]
    }
    template: {
      containers: [
        {
          name: 'panel'
          image: '${acr.properties.loginServer}/observatorio-panel:${version}'
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: concat(comunes, [
            { name: 'AZURE_CLIENT_ID', value: idPanel.properties.clientId }
            { name: 'AUTH', value: 'swa' }
            { name: 'JOB_DIARIO_ID', value: jobs[0].id }
            { name: 'JOB_COMPLETO_ID', value: jobs[1].id }
          ])
          probes: [{ type: 'Readiness', httpGet: { path: '/api/salud', port: 8000 } }]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 2 }
    }
  }
}

resource vinculo 'Microsoft.Web/staticSites/linkedBackends@2023-12-01' = {
  parent: swa
  name: 'api'
  properties: { backendResourceId: api.id, region: location }
}

resource avisar 'Microsoft.Insights/actionGroups@2023-01-01' = if (!empty(correoAlertas)) {
  name: 'ag-observatorio'
  location: 'global'
  tags: tags
  properties: {
    enabled: true
    groupShortName: 'observat'
    emailReceivers: [{ name: 'equipo', emailAddress: correoAlertas, useCommonAlertSchema: true }]
  }
}

resource alertaFallo 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = if (!empty(correoAlertas)) {
  name: 'alerta-observatorio-fallo'
  location: location
  tags: tags
  properties: {
    displayName: 'Una ejecución del Observatorio ha fallado'
    severity: 2
    enabled: true
    scopes: [registros.id]
    evaluationFrequency: 'PT1H'
    windowSize: 'PT1H'
    // En el primer despliegue la tabla todavía no existe.
    skipQueryValidation: true
    criteria: {
      allOf: [
        {
          query: 'ContainerAppConsoleLogs_CL | where Log_s has \'"evento": "ejecucion"\' and Log_s has \'"estado": "fallida"\''
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
        }
      ]
    }
    actions: { actionGroups: [avisar.id] }
  }
}

output panel string = swa.name
output urlPanel string = 'https://${swa.properties.defaultHostname}'
output urlApi string = 'https://${api.properties.configuration.ingress.fqdn}'
