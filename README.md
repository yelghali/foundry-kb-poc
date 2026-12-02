# Foundry + AI Search KB tool-call reproduction

Terraform infrastructure, azd orchestration, two prompt agents and one **real
Foundry-hosted container agent**. All contract text is synthetic. This reproduces
the field names/types and 1536-dimensional vector in the supplied screenshots,
not the original 16,416 documents or confidential contract terms.

## Architecture

```text
Synthetic contract chunks -> embedding deployment -> AI Search contract-index
                                                       |
                          knowledge source -> contract-kb (answer synthesis)
                                                       |
                       +-------------------------------+
                       |                               |
Foundry prompt KB agent -- MCP + project identity      |
Foundry hosted agent ----- MCP + agent identity --------+
Foundry prompt index agent -- native Azure AI Search tool -> contract-index
```

Resources live in a dedicated `rg-<environment>` resource group. Foundry and the
models default to East US 2; Search defaults to Sweden Central because East US 2
rejected new Search services with `InsufficientResourcesAvailable` during this
run. Cross-region traffic is intentional for the demo, not a production design.
Terraform's `search_location` variable controls this independently.

## Run (PowerShell)

Prerequisites: Azure CLI, azd, Terraform >=1.9, Python 3.12, PowerShell 7, and
Docker Desktop with Linux containers. The signed-in identity needs resource and
role-assignment creation permissions, plus permission to create hosted agents
and their Entra identities. Model/hosted-agent availability and quota vary by region.

```powershell
az login
azd auth login
azd env new my-kb-demo
azd env set AZURE_SUBSCRIPTION_ID (az account show --query id -o tsv)
azd env set AZURE_LOCATION eastus2
azd env set AZURE_PRINCIPAL_ID (az ad signed-in-user show --query id -o tsv)

azd provision
# postprovision creates .venv, installs dependencies, seeds the index/KB,
# and creates both prompt agents.

.\scripts\deploy-hosted.ps1
.\.venv\Scripts\python.exe scripts\demo.py test
.\.venv\Scripts\python.exe scripts\demo.py test_hosted
.\.venv\Scripts\python.exe scripts\demo.py diagnose_index

# Optional deliberate failures; creates only isolated diag-* agents:
.\.venv\Scripts\python.exe scripts\demo.py negative
```

If a corporate network cannot fetch files from PyPI, pass an approved,
unauthenticated package mirror to the container build:

```powershell
.\scripts\deploy-hosted.ps1 -PackageIndex https://packagefeedproxy.microsoft.io/pypi/simple/
```

Never pass a credential-bearing URL as a Docker build argument.

Terraform provisions the account, project, model deployments, Search, registry,
connections and RBAC. azd's hook configures the preview data-plane resources and
prompt agents. The hosted deployment script builds/pushes the container, creates
a Foundry hosted agent version, waits for `active`, and grants that agent's
separate principal Search Index Data Reader. Role propagation can take several
minutes before the first hosted query succeeds.

The Search API version is deliberately pinned to `2025-11-01-preview` throughout
the KB, direct probes and MCP URL. Use consistent versions when comparing with
another setup; newer stable/preview versions have different retrieval behavior.

### Tests and evidence

```powershell
terraform -chdir=infra init
terraform -chdir=infra validate
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Live tests write ignored JSON evidence under [artifacts](./artifacts):

- Search semantic query and returned chunks.
- Direct KB retrieve response, references and retrieval activity.
- MCP `tools/list` result, including the actual input schema.
- Direct MCP `tools/call` with the advertised `queries: string[]` input.
- Prompt agent Responses API output with tool calls, errors and citations.
- Hosted agent version/identity and grounded response.
- Negative responses with detailed service errors rather than the portal banner.

The positive tests require actual retrieved evidence, not merely HTTP 200 or
an agent's plausible answer. Prompt-agent tests require tool execution,
retrieved evidence and source citations: annotations, links to retrieved URLs,
or a document/section/page reference matching retrieved metadata. Model citation
formatting varies, so missing structured annotations alone isn't a retrieval
failure. The hosted test requires the seeded handover location
and clause reference (its text adapter doesn't preserve structured annotations).
The hosted container itself refuses a response without a successful MCP call.

Do not commit tokens, keys, Terraform state, azd environment files or response
artifacts containing customer data. This sample uses Entra authentication only,
with local API-key authentication disabled on Search and Foundry.

## Troubleshooting the screenshot's generic error

### Standalone diagnostic for another environment

#### Portal-created agent: no toolbox required

For an agent configured in the Foundry portal, use `--portal-agent`. This mode
**creates no toolbox, agent, connection, or role assignment**. It discovers the
saved agent's native Search/MCP tools and referenced connections, calls their
Search endpoints using the CLI user's token, and invokes the **same saved agent
version** through Foundry. No manually supplied connection names are required.

```bash
bash scripts/test-foundry-iq.sh --portal-agent \
  --project-endpoint "https://<foundry>.services.ai.azure.com/api/projects/<project>" \
  --agent-name "<name-from-portal>" --agent-version "18" \
  --query "Where are the mooring chains delivered? Cite sources."
```

PowerShell can call the identical engine:

```powershell
.\scripts\test-foundry-iq.ps1 --portal-agent `
  --project-endpoint "https://<foundry>.services.ai.azure.com/api/projects/<project>" `
  --agent-name "<name-from-portal>" --agent-version "18" `
  --query "Where are the mooring chains delivered? Cite sources."
```

Both `.ps1` and `.sh` launchers accept the same `--flags`, use the shared Python
engine, and preserve exit codes: 0 for passing probes, 1 for diagnostic failures,
2 for invalid arguments. Both require the dependencies in `requirements.txt`.
Failures print available errors and save JSON evidence; a generic service error
may remain generic, so this is not a guarantee of backend trace visibility.

For intermittent failures, add `--repeat 5 --interval 2`. Each saved agent version
is pinned for the whole run, each attempt creates a fresh response (no shared
conversation), and the OpenAI client's automatic retries are disabled. Per-attempt
files contain UTC start time, duration, available request IDs, response/error,
tool arguments and whether retrieval actually executed. `agent-N-attempt-summary.json`
counts passing/failing retrieval probes; **any failure keeps exit code 1**, even if
a later attempt succeeds. Calls incur usage charges.

Compare two separate runs:
- `--query "Hello"` with default tool choice: a greeting with only `mcp_list_tools`
  is explicitly not counted as successful retrieval.
- A relevant document question with `--force-tool --repeat 5`: tests actual tool
  execution. Forced tool choice is an isolation experiment, not identical UI behavior.

Do not share raw evidence without review: it can contain customer documents and
questions. No retry loop silently turns intermittent errors into a passing run.

Save changes in the portal first. Omit `--agent-version` to select the newest saved
version (not necessarily the portal's currently selected version). This supports
the current versioned Foundry agents API, not classic `asst_*` assistants.
The invocation defaults to the agent's tool-choice behavior; `--force-tool` is
an explicit separate test that requires a tool call. A completed answer without
retrieval is reported as an inconclusive/failed retrieval probe, not proof it works.

Use `--subscription <subscription-id>` to select the Azure CLI credential context
without changing the machine's default subscription. This matters when multiple
tenants are signed in; local admin/control-plane access does not automatically
grant Foundry data-plane access.

Evidence includes:
- `agent-N-configuration.json`: selected version, model and tool routing (no
  embedded authorization/header values or agent instructions).
- `agent-N-tool-M-connection-*.json`: connection target, auth type and metadata,
  without credential values.
- `agent-N-tool-M-admin-*.json`: direct index, KB retrieve, MCP discovery/call.
- `agent-N-response.json`: saved agent response/error and available request IDs.
- `agent-N-execution.json`: whether a successful response actually called retrieval.

Portal mode builds KB MCP arguments from the advertised `inputSchema`, including
`queries` and minimal-retrieval `query_variants` string arrays. If direct retrieve
explicitly rejects `messages` for minimal reasoning, it preserves that response
and retries with `intents: [{type: "semantic", search: "..."}]`. These contract
errors from older diagnostic versions are not evidence of an RBAC failure.

These are real API calls to the saved portal configuration, not browser automation
or the customer's original conversation. Session history/unsaved UI changes can
therefore differ. Direct Search probes use the admin, while the saved agent uses
its configured connection. A generic agent error can remain generic: this mode
doesn't claim to expose service-side telemetry unavailable to the API.

**Verified no-toolbox reproduction:** direct KB retrieve and KB MCP both passed,
but the saved `diag-no-auth` agent returned HTTP 400 `tool_user_error`, reproducing
the customer's symptom shape. Its known cause in this demo is missing MCP auth;
that does not establish the customer's cause. The two healthy saved agents also
passed, with actual retrieval calls confirmed. No customer resources were accessed.

[scripts/test-foundry-iq.py](./scripts/test-foundry-iq.py) uses the **current
`az login` identity** (the resource-creating administrator in this scenario).
It does not use this repository's azd environment. It changes no RBAC, indexes,
KBs, connections or existing agents. It creates a uniquely named diagnostic
toolbox **only in the original mode without `--portal-agent`** and deletes it
afterwards; `--keep-toolbox` retains it for inspection.
Toolbox creation requires project tool-management permissions even for an
administrator with control-plane Owner access.

```powershell
az login
.\.venv\Scripts\python.exe scripts\test-foundry-iq.py `
  --project-endpoint "https://<foundry>.services.ai.azure.com/api/projects/<project>" `
  --search-endpoint "https://<search>.search.windows.net" `
  --index "<index-name>" `
  --knowledge-base "<kb-name>" `
  --search-connection "<existing-native-search-connection-name>" `
  --kb-connection "<existing-kb-mcp-connection-name>" `
  --api-version "2025-11-01-preview" `
  --agent-name "<existing-agent-name>" `
  --query "Where are the mooring chains delivered?"
```

Use the **same Search API version as your existing KB MCP connection**, not
necessarily the example version above. Repeat `--agent-name` to test multiple
agents. Select `--query-type` if your native tool uses a query mode other than
`simple`. Connection names must refer to the **existing connections** used by
your failing agents; the script doesn't create replacement credentials.

The script compares:

1. Index query, KB retrieve (including activity errors), and KB MCP call using
   the **admin's Search token**.
2. Existing agent calls with tool execution required.
3. Raw native Search and KB calls through a temporary **Foundry toolbox using
   the specified project connections**. The KB call therefore exercises the
   connection's configured authentication, not an admin Search token injected
   into the tool.

Each probe records HTTP status, available request IDs, response/error payload
and pass/fail. Evidence goes into a new ignored diagnostic directory under
`artifacts`; exit code **1** means at least one probe/setup/cleanup failed.
Do not treat admin-path success as proof of project-identity access. A different
connection auth type (for example user passthrough) also changes the caller.
The toolbox helps expose the failure but isn't the original agent's trace.

Validated against the deployed demo: all seven standalone probes passed, and a
separate run against the intentionally unauthenticated agent captured HTTP 400
`tool_user_error` and its request ID. Thirteen unit tests cover the demo and
diagnostic error/citation handling. Toolbox tool names are read from discovery
(the service can advertise `kb___knowledge_base_retrieve`, not `kb.knowledge_base_retrieve`).

**Privacy/cost:** evidence can contain retrieved customer text and agent
responses. Protect the output directory and review before sharing. Tokens and
Authorization request headers are not saved. These tests invoke real retrieval
and models and can incur charges. The script does not deliberately revoke roles
to manufacture a failure; run it against the setup that currently fails.

### Apply Search RBAC to the project identity

[scripts/set-project-search-rbac.ps1](./scripts/set-project-search-rbac.ps1)
resolves the Foundry project's **managed-identity principal ID** from its ARM
resource ID, then creates assignments **on the Search service**.
It is a separate, explicit write operation; the diagnostic never runs it.

```powershell
$projectId = "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.CognitiveServices/accounts/<foundry>/projects/<project>"
$searchId = "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Search/searchServices/<search>"

# KB MCP using ProjectManagedIdentity: read-only document access.
.\scripts\set-project-search-rbac.ps1 `
  -ProjectResourceId $projectId -SearchResourceId $searchId

# If also configuring the native index tool: broader documented role set.
.\scripts\set-project-search-rbac.ps1 `
  -ProjectResourceId $projectId -SearchResourceId $searchId -IncludeNativeIndex
```

| Mode | Roles assigned to the **project managed identity** at Search scope |
|---|---|
| Default: KB MCP | Search Index Data Reader |
| `-IncludeNativeIndex` | Reader + Search Service Contributor + Search Index Data Contributor |

The native set is **not a claim of minimum permissions**; Contributor adds
document-write permissions. Our demo passed with project Reader + Search Service
Contributor and the additional account-level native roles described below.
Assigning roles to the project doesn't change an `AAD`/account-identity connection
into `ProjectManagedIdentity`; check which identity your connection actually uses.
If it uses the account identity, project-only assignments cannot fix that path.
The admin needs role-assignment write permission (for example Owner or Role Based
Access Control Administrator). Allow time for propagation, then rerun diagnostics.

### Bash versions (Linux, macOS, Azure Cloud Shell, Git Bash)

The native Bash RBAC script has the same behavior as the PowerShell version.
The Bash diagnostic launcher delegates to the shared Python probe engine rather
than duplicating MCP parsing. It forwards every argument and the exact exit code,
works from any working directory, and uses the repository's virtual environment
if available. Set `PYTHON` to an executable path to override interpreter selection.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
az login

project_id="/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.CognitiveServices/accounts/<foundry>/projects/<project>"
search_id="/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Search/searchServices/<search>"

bash scripts/set-project-search-rbac.sh \
  --project-resource-id "$project_id" --search-resource-id "$search_id"

# Optional broader native-index permissions, including document writes:
# bash scripts/set-project-search-rbac.sh \
#   --project-resource-id "$project_id" --search-resource-id "$search_id" \
#   --include-native-index

bash scripts/test-foundry-iq.sh \
  --project-endpoint "https://<foundry>.services.ai.azure.com/api/projects/<project>" \
  --search-endpoint "https://<search>.search.windows.net" \
  --index "<index-name>" --knowledge-base "<kb-name>" \
  --search-connection "<existing-native-search-connection-name>" \
  --kb-connection "<existing-kb-mcp-connection-name>" \
  --api-version "2025-11-01-preview" \
  --agent-name "<existing-agent-name>" \
  --query "Where are the mooring chains delivered?"
```

In Git Bash on Windows, an existing `.venv/Scripts/python.exe` is selected
automatically; Linux virtual-environment activation isn't needed. The RBAC script
disables MSYS ARM-ID path conversion. Both scripts preserve paths with spaces.
An authenticated Cloud Shell session can use its existing `az login` context.

The banner **"A user error occurred while executing a tool call"** isn't enough
to identify a root cause. The original resource configuration and backend error
are not present in the screenshots. A working Search portal chat proves neither
the Foundry caller's RBAC nor its connection audience.

Check the failing boundary in this order:

1. **Index**: semantic configuration, searchable/retrievable content, vector
   dimensions and vectorizer deployment must match. This demo keeps the custom
   metadata fields and nonretrievable embedding; these alone are not evidence
   of an MCP schema problem.
2. **Direct KB retrieval**: inspect `activity` errors and references. Search's
   managed identity needs Cognitive Services OpenAI User on the model resource
   for query planning/answer synthesis and embedding vectorization.
3. **MCP discovery and invocation**: a Search index REST endpoint is not an MCP
   server. The KB URL must be
   `https://<search>.search.windows.net/knowledgebases/<kb>/mcp?api-version=...`.
   Inspect `tools/list` and use the exact advertised argument schema.
4. **Foundry connection**: the KB uses a `RemoteTool` connection with
   `authType: ProjectManagedIdentity`, `audience: https://search.azure.com/`,
   and `project_connection_id: kb-mcp` on the agent's MCP tool. Signing in locally
   does not give the service's project identity access.
5. **RBAC by caller**:
   - Operator: Search Service Contributor + Search Index Data Contributor to
     create schema and upload documents; Search Index Data Reader to query.
   - KB prompt agent: **project** identity has Search Index Data Reader.
   - Native index tool: documented keyless setup grants the **Foundry account**
     identity Search Service Contributor + Search Index Data Contributor.
     The demo also gives the project identity Search Service Contributor for
     index metadata alongside its Reader role. This is broader than KB-only
     retrieval; don't assume both paths use the same permissions.
   - Hosted direct-MCP path: the **agent's dedicated identity** has Search Index
     Data Reader. Container code obtains a Search-scoped token at request time.
6. **Networking**: identity permissions do not bypass Search firewalls/private
   endpoints. This demo uses authenticated public endpoints to isolate that axis.
7. **Backend evidence**: inspect Responses `status`, `error`, MCP call `error`,
   response/request IDs, and KB activity rather than diagnosing from the banner.
8. **Retrieval quota/billing**: a November 21, 2026
   [matching community report](https://learn.microsoft.com/en-us/answers/questions/6078329/every-knowledge-base-retrieve-call-fails-with-tool)
   resolved the same generic KB tool error by discovering **HTTP 402** on a direct
   retrieve request using the **same API version as MCP**. Its free Knowledge
   Retrieval quota was exhausted; enabling Standard knowledge retrieval resolved
   that reported case. This is separate from semantic ranking quota and is not
   proof of the cause in your original setup. Check before enabling a paid tier.

`demo.py negative` creates a missing-auth MCP agent and an agent pointing at an
index REST URL as if it were MCP. It never revokes working identities' roles or
changes the working connection.

`demo.py diagnose_index` exposes the same native Search configuration through a
diagnostic Foundry toolbox and calls its MCP endpoint directly. This bypasses
the generic agent error wrapper without replacing the managed retrieval tool.

### Verified Azure run: November 30, 2026

Deployed environment: `kbrepro1130`, resource group `rg-kbrepro1130`.

- Foundry project:
  `https://fdykb4931fb147c.services.ai.azure.com/api/projects/kb-repro`
- Search: `https://srchkb4931fb147c.search.windows.net`
- Prompt agents: `contract-index-agent`, `contract-kb-agent`.
- Hosted container agent: `contract-hosted-agent`.
- Index: `contract-index`; knowledge source: `contract-source`; KB: `contract-kb`.
- Eight synthetic contract chunks, including precedence and competing delivery clauses.

Final validation passed: Terraform validation, eight focused unit tests, six live
Search/KB/prompt-agent checks, and the hosted-agent end-to-end query. The two
deliberately misconfigured agents reproduced the generic tool-call failure.
Resources are left deployed for inspection; see cleanup below to stop charges.

**Reproduced:** native agent HTTP 400 `tool_user_error`, with exactly the banner
in the screenshot, while direct Search, direct KB, KB MCP and the KB prompt agent
worked. A diagnostic toolbox revealed the native tool's underlying JSON-RPC error:

```json
{
  "code": -32602,
  "message": "Access denied. Check your permissions or managed identity access to the search service."
}
```

In this case, `-32602` carried an authorization error, not proof of invalid tool
arguments. The native path recovered after account Search roles, project metadata
access and RBAC propagation. These changes were not independently ablated, so
this run does not establish which individual assignment was decisive.
The same custom index schema then worked without renaming fields or changing MCP
serialization. The KB's advertised input was `queries: string[]`; the native
tool's advertised input was `query: string`. That difference is valid.

Raw before/after evidence is in ignored local artifacts:
[original native access error](./artifacts/index-toolbox-call.json),
[native recovered result](./artifacts/native-tool-result.json),
[positive matrix](./artifacts/test-summary.json), and
[hosted response](./artifacts/hosted-response.json).
The original screenshots' tenant/configuration were not accessible; this identifies
the cause of the demo's reproduced failure, **not a proven diagnosis of the
original customer's failure**.

The native tool selected searchable string fields and omitted numeric page
metadata from its textual grounding. To prevent invented page references,
seeding includes the document/section/page header in the synthetic content.
The KB separately returns those metadata fields through `sourceDataFields`.
This improves reference quality; it was not the tool-call authorization fix.

### Official references

- [Connect Foundry IQ KB to an agent](https://learn.microsoft.com/azure/foundry/agents/how-to/foundry-iq-connect)
- [Connect a native Search index tool](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/ai-search)
- [KB retrieve and MCP endpoint](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-retrieve)
- [Create a KB](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-create-knowledge-base)
- [Deploy a hosted agent](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent)

Microsoft Q&A also contains reports of MCP input-schema validation failures.
Those are hypotheses to compare with the actual error, not proof that this
Search schema is invalid or that a managed Search KB requires a JSON-RPC adapter.
A separate [native index tool report](https://learn.microsoft.com/en-in/answers/questions/5898622/foundry-agent-user-tool-error-when-connecting-to-a)
describes `query` versus `search` payload mapping. A tool argument named `query`
isn't by itself evidence of a bug: the internal adapter should translate it.
Only treat it as that failure if the actual downstream REST request is malformed.

## Costs and cleanup

### Customer-shaped index reproduction

`scripts/create-customer-repro.py` created a separate reproduction in the original
demo subscription using synthetic contract data:

- Index: `seap-schema-repro`
- Knowledge source: `seap-schema-source`
- KB: `seap-schema-kb`
- Project connection: `seap-schema-mcp` (project managed identity)
- Foundry agent: `seap-schema-agent`, version `1`

It preserves the shared index's field attributes, 1536-dimensional retrievable
vectors, semantic configuration without a default, and HNSW profile **without
a vectorizer**. The KB knowledge source explicitly selects `seap-semantic-config`.
Direct KB retrieval and the Foundry KB agent both passed live tests on
December 2, 2026. Thus these index settings alone do not reproduce the customer's
Foundry KB failure. The KB model/API/connection match this demo, not necessarily
the customer's. The script refuses to overwrite an existing reproduction index.
Evidence is saved locally under `artifacts/seap-schema-*.json`.

#### Ada-002 customer follow-up

Run `python scripts/create-customer-repro.py --ada` after deploying
`text-embedding-ada-002` version 2 and `gpt-5-mini` in the demo account. This creates
the separate `seap-ada-repro` index, `seap-ada-kb`, and `seap-ada-agent`. It uses
1536-dimensional ada vectors, a matching query vectorizer, the customer-shaped
fields/semantic configuration, and MCP API `2026-08-01-preview`. `--resume`
explicitly permits updating this reproduction after a partial run.

Live verification on December 2 passed: ada text-vector query, direct KB retrieve,
schema-discovered MCP call, and gpt-5-mini agent with successful tool execution.
Sending the old hardcoded `queries` reproduced the customer's exact
`arguments.query_variants` error; using the discovered schema succeeded.
This does not reproduce or explain their separate generic agent failure.
The KB planner remains this demo's gpt-4.1-mini; the customer file KB activity
showed gpt-5.4. The newer customer vectorizer JSON wasn't provided, so this is a
functional ada-002 match, not a byte-for-byte clone of their updated index.

Public research:
- [github/gh-aw#79145](https://github.com/github/gh-aw/issues/79145) reports the
  same `queries`/`query_variants` contract mismatch in a different connector.
  It corroborates the diagnostic bug, not a proven Foundry portal defect.
- [Knowledge retrieval quota report](https://learn.microsoft.com/en-us/answers/questions/6078329/every-knowledge-base-retrieve-call-fails-with-tool)
  reports generic agent errors caused by hidden HTTP 402. The customer's supplied
  successful retrieve response does not demonstrate quota exhaustion.

Search Basic and ACR Basic accrue charges while provisioned. Model calls,
semantic ranking beyond included allowances, hosted compute, and cross-region
traffic may also be billed. These are demo resources, not free-tier guarantees.

Delete the hosted agent (including its platform-managed runtime) before removing
the resource group:

```powershell
.\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'scripts'); from demo import Demo; d=Demo(); d.project.agents.delete(agent_name='contract-hosted-agent')"
azd down --purge --force
```

This removes only this environment's resources. Keep the local azd Terraform
state until cleanup finishes. Don't run cleanup against another environment.
