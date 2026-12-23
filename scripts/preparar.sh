#!/usr/bin/env bash
# Prepara un entorno de Azure. Se ejecuta una vez por entorno, con rol Owner sobre la suscripción o el grupo.
# Uso: scripts/preparar.sh lab propietario/repositorio [region]
set -euo pipefail

entorno=${1:?Indica lab o prod}
repo=${2:?Indica propietario/repositorio}
region=${3:-swedencentral}
grupo="rg-observatorio-${entorno}"
cd "$(dirname "$0")/.."

echo "Suscripción: $(az account show --query name -o tsv)"
echo "Grupo:       ${grupo} (${region})"
read -rp "¿Continuar? [s/N] " ok
[[ $ok == [sS] ]] || exit 1

for p in Microsoft.App Microsoft.CognitiveServices Microsoft.ContainerRegistry Microsoft.DocumentDB \
         Microsoft.Insights Microsoft.KeyVault Microsoft.ManagedIdentity Microsoft.OperationalInsights Microsoft.Web; do
  az provider register --namespace "$p" --wait >/dev/null
done

az group create -n "$grupo" -l "$region" -o none
az deployment group create -g "$grupo" -n base -f infra/base.bicep \
  -p entorno="$entorno" repositorio="$repo" -o none
salida() { az deployment group show -g "$grupo" -n base --query "properties.outputs.$1.value" -o tsv; }
kv=$(salida keyVault)

# El valor pasa por un fichero temporal para que no aparezca en la lista de procesos.
guardar() {
  local tmp; tmp=$(mktemp); printf '%s' "$2" >"$tmp"
  for _ in {1..10}; do  # El permiso recién asignado tarda en propagarse.
    if az keyvault secret set --vault-name "$kv" -n "$1" --file "$tmp" --encoding utf-8 -o none 2>/dev/null; then
      rm -f "$tmp"; return 0
    fi
    sleep 15
  done
  rm -f "$tmp"; echo "No se pudo guardar el secreto $1" >&2; return 1
}
read -rsp "Clave de Jev (TYPESAFE_API_KEY): " clave; echo
guardar typesafe-api-key "$clave"
read -rsp "URL del flujo de Power Automate (Intro para omitir): " url; echo
con_webhook=false
if [[ -n $url ]]; then guardar webhook-avisos "$url"; con_webhook=true; fi

cat <<FIN

Listo. En GitHub, crea el entorno «${entorno}» (Settings > Environments) con estas variables:
  AZURE_CLIENT_ID        $(salida githubClientId)
  AZURE_TENANT_ID        $(az account show --query tenantId -o tsv)
  AZURE_SUBSCRIPTION_ID  $(az account show --query id -o tsv)
  AZURE_RESOURCE_GROUP   ${grupo}
  CON_WEBHOOK            ${con_webhook}
  CORREO_ALERTAS         (opcional)
FIN
