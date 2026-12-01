#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'USAGE'
Usage: set-project-search-rbac.sh --project-resource-id ARM_ID --search-resource-id ARM_ID [--include-native-index]

Assigns Search Index Data Reader to the Foundry PROJECT managed identity.
--include-native-index also grants Search Service Contributor and
Search Index Data Contributor (includes document writes).
Uses the current az login. Existing assignments are skipped.
USAGE
}

project_id=""
search_id=""
include_native=false
while (($#)); do
    case "$1" in
        --project-resource-id|--search-resource-id)
            if [[ -z "${2-}" || "${2-}" == --* ]]; then
                printf 'Missing value for %s\n' "$1" >&2
                exit 2
            fi
            if [[ "$1" == --project-resource-id ]]; then
                project_id="${2%/}"
            else
                search_id="${2%/}"
            fi
            shift 2
            ;;
        --include-native-index) include_native=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown argument: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
done
if [[ -z "$project_id" || -z "$search_id" ]]; then
    usage >&2
    exit 2
fi

command -v az >/dev/null || { printf 'Azure CLI is required; run az login first.\n' >&2; exit 1; }
# Git Bash must not translate ARM resource IDs into Windows filesystem paths.
export MSYS_NO_PATHCONV=1
principal_id=$(az rest --method get \
    --url "https://management.azure.com${project_id}?api-version=2025-06-01" \
    --query identity.principalId --output tsv | tr -d '\r')
if [[ -z "$principal_id" || "$principal_id" == null || "$principal_id" == None ]]; then
    printf 'Project has no system-assigned managed identity principalId.\n' >&2
    exit 1
fi

roles=("Search Index Data Reader")
if [[ "$include_native" == true ]]; then
    roles+=("Search Service Contributor" "Search Index Data Contributor")
fi
existing=$(az role assignment list --scope "$search_id" \
    --query "[?principalId=='${principal_id}'].roleDefinitionName" --output tsv | tr -d '\r')
for role in "${roles[@]}"; do
    if grep -Fxq -- "$role" <<<"$existing"; then
        printf "Already assigned: '%s' to project principal %s.\n" "$role" "$principal_id"
        continue
    fi
    az role assignment create --assignee-object-id "$principal_id" \
        --assignee-principal-type ServicePrincipal --role "$role" --scope "$search_id" --output none
    printf "Assigned '%s' to project principal %s at Search service scope.\n" "$role" "$principal_id"
done
printf "Allow several minutes for RBAC propagation. This does not change the connection's authentication identity.\n"
