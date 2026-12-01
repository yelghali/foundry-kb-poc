#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
rbac="$repo_root/scripts/set-project-search-rbac.sh"
project="/subscriptions/test/resourceGroups/demo/providers/Microsoft.CognitiveServices/accounts/foundry/projects/project"
search="/subscriptions/test/resourceGroups/demo/providers/Microsoft.Search/searchServices/search"

az() {
    case "$1 $2 $3" in
        "rest --method get")
            if [[ "$AZ_TEST_SCENARIO" == missing-identity ]]; then
                return 0
            fi
            printf 'test-principal\r\n'
            ;;
        "role assignment list")
            if [[ "$AZ_TEST_SCENARIO" == cli-failure ]]; then
                printf 'Simulated authorization failure\n' >&2
                return 73
            fi
            if [[ "$AZ_TEST_SCENARIO" == existing ]]; then
                printf 'Search Index Data Reader\r\n'
            fi
            ;;
        "role assignment create") printf 'CREATE:%s\n' "$*" ;;
        *) printf 'Unexpected Azure CLI call: %s\n' "$*" >&2; return 99 ;;
    esac
}
export -f az

output=$(AZ_TEST_SCENARIO=existing bash "$rbac" --project-resource-id "$project" --search-resource-id "$search")
[[ "$output" == *"Already assigned:"* && "$output" != *"CREATE:"* ]]
printf 'PASS Bash RBAC existing assignment is skipped\n'

output=$(AZ_TEST_SCENARIO=new bash "$rbac" --project-resource-id "$project" --search-resource-id "$search" --include-native-index)
[[ $(grep -c '^CREATE:' <<<"$output") -eq 3 ]]
[[ "$output" == *"--role Search Service Contributor --scope $search"* ]]
[[ "$output" == *"--role Search Index Data Contributor --scope $search"* ]]
printf 'PASS Bash RBAC native role set and ARM scope forwarding\n'

for scenario in missing-identity cli-failure; do
    if output=$(AZ_TEST_SCENARIO="$scenario" bash "$rbac" --project-resource-id "$project" --search-resource-id "$search" 2>&1); then
        printf 'FAIL: expected %s to fail\n' "$scenario" >&2
        exit 1
    fi
    [[ "$output" != *"CREATE:"* ]]
    printf 'PASS Bash RBAC rejects %s without assigning roles\n' "$scenario"
done

if output=$(bash "$rbac" --project-resource-id 2>&1); then
    printf 'FAIL: missing RBAC argument was accepted\n' >&2
    exit 1
fi
[[ "$output" == *"Missing value"* ]]
printf 'PASS Bash RBAC missing arguments rejected\n'

output=$(cd / && bash "$repo_root/scripts/test-foundry-iq.sh" --help)
[[ "$output" == *"--project-endpoint"* && "$output" == *"--kb-connection"* ]]
printf 'PASS Bash diagnostic launcher works outside repository\n'

if output=$(bash "$repo_root/scripts/test-foundry-iq.sh" 2>&1); then
    printf 'FAIL: diagnostic missing arguments were accepted\n' >&2
    exit 1
else
    [[ $? -eq 2 ]]
fi
printf 'PASS Bash diagnostic preserves Python argument-error exit code\n'
