# Benefits Review Hosted Agent - End-to-End Deployment Runbook

This runbook deploys the Benefits Review container as a Microsoft Foundry hosted
agent using the Invocations protocol. It is written for PowerShell 7 on Windows
and uses the `benefits-review-sol-comparison-v4-4` branch.

## Scope

This procedure starts with existing Azure resources. It does not provision the
Azure subscription, Microsoft Foundry resource and project, Azure Container
Registry (ACR), or model deployment.

Required existing resources:

- An Azure subscription and resource group.
- A Microsoft Foundry resource and project.
- An ACR instance accessible from the Foundry project.
- An approved model deployment in the Foundry project.
- Permission to push images, register hosted agents, and create role assignments.

Do not place credentials, source profiles, golden datasets, or production
identifiers in source control. Replace every value enclosed in angle brackets.

## 1. Open PowerShell and verify prerequisites

```powershell
$ErrorActionPreference = "Stop"

git --version
az version
python --version
docker version  # Required only for the local Docker fallback.
```

Azure CLI 2.80 or later is recommended. Use PowerShell 7 rather than Windows
PowerShell 5.1.

## 2. Define deployment variables

Run this block once in the deployment shell:

```powershell
$SubscriptionId = "<SUBSCRIPTION_ID>"
$ResourceGroup = "<RESOURCE_GROUP>"
$FoundryResource = "<FOUNDRY_RESOURCE>"
$ProjectName = "<PROJECT_NAME>"
$AcrName = "<ACR_NAME>"
$ModelDeployment = "<APPROVED_MODEL_DEPLOYMENT>"

$RepositoryUrl = "https://github.com/ratul442/benefits-intelligence-agents.git"
$Branch = "benefits-review-sol-comparison-v4-4"
$AgentName = "benefits-review"
$ImageRepository = "benefits-review"
$ImageTag = "handover-v1-$(Get-Date -Format 'yyyyMMdd-HHmm')"
$PromptVersion = "2026-11-sol-comparison-v4-4"
$CatalogMode = "standard"

$BaseUrl = "https://$FoundryResource.services.ai.azure.com/api/projects/$ProjectName"
$AccountScope = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.CognitiveServices/accounts/$FoundryResource"
$AcrScope = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.ContainerRegistry/registries/$AcrName"
```

Use a unique image tag for every deployment. Never reuse a production tag.

## 3. Clone the designated branch

```powershell
git clone --branch $Branch --single-branch $RepositoryUrl
Set-Location .\benefits-intelligence-agents\benefits-review

git branch --show-current
git rev-parse HEAD
git status --short
```

Expected branch:

```text
benefits-review-sol-comparison-v4-4
```

Record the commit returned by `git rev-parse HEAD` in the release evidence.

## 4. Authenticate to Azure

```powershell
az login
az account set --subscription $SubscriptionId
az account show --query "{subscription:id, tenant:tenantId, user:user.name}" -o table
```

Confirm the subscription before continuing.

## 5. Validate source and catalogs

Create an isolated Python environment and run the regression suite:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Validate the packaged Standard catalog:

```powershell
$CatalogDocument = Get-Content .\data\catalog\datapoints_catalog.json -Raw | ConvertFrom-Json
$CatalogItems = if ($CatalogDocument.items) { $CatalogDocument.items } else { $CatalogDocument }
$CatalogKeys = @($CatalogItems | ForEach-Object { $_.comparison_key })
$UniqueCatalogKeys = @($CatalogKeys | Sort-Object -Unique)

if ($CatalogItems.Count -ne 160) {
    throw "Expected 160 catalog rows; found $($CatalogItems.Count)."
}
if ($UniqueCatalogKeys.Count -ne 160) {
    throw "Expected 160 unique comparison keys; found $($UniqueCatalogKeys.Count)."
}
if ($CatalogKeys | Where-Object { [string]::IsNullOrWhiteSpace($_) }) {
    throw "One or more catalog rows have an empty comparison_key."
}

Write-Host "Catalog validation passed: 160 rows and 160 unique keys."
```

When deploying `CATALOG_MODE=simplified`, run the same checks against
`data/catalog/datapoints_catalog_simplified.json` and confirm that its key set
matches the approved Standard catalog.

Stop if any test or catalog check fails.

## 6. Verify Azure resources

```powershell
az acr show --name $AcrName --resource-group $ResourceGroup --query "{name:name,loginServer:loginServer,provisioningState:provisioningState}" -o table

az cognitiveservices account show `
  --name $FoundryResource `
  --resource-group $ResourceGroup `
  --query "{name:name,kind:kind,location:location,provisioningState:properties.provisioningState}" -o table
```

Confirm that the approved model deployment exists. The exact Azure CLI command
depends on the resource type and API generation; the deployment must be visible
in the Foundry project before the hosted agent is registered.

## 7. Build and push the Linux container

### Preferred: ACR cloud build

```powershell
az acr build `
  --registry $AcrName `
  --image "$ImageRepository`:$ImageTag" `
  --platform linux/amd64 `
  --file Dockerfile `
  --no-logs .

az acr task list-runs --registry $AcrName --output table
```

The newest build must report `Succeeded`.

### Fallback: local Docker build and push

Use this only when ACR cloud build is blocked:

```powershell
$AcrLoginServer = az acr show --name $AcrName --query loginServer -o tsv
az acr login --name $AcrName

docker build --platform linux/amd64 --tag "$AcrLoginServer/$ImageRepository`:$ImageTag" .
docker push "$AcrLoginServer/$ImageRepository`:$ImageTag"
```

## 8. Capture the immutable image digest

```powershell
$AcrLoginServer = az acr show --name $AcrName --query loginServer -o tsv

$ImageDigest = az acr manifest list-metadata `
  --registry $AcrName `
  --name $ImageRepository `
  --query "[?contains(tags, '$ImageTag')].digest | [0]" -o tsv

if (-not $ImageDigest -or -not $ImageDigest.StartsWith("sha256:")) {
    throw "Unable to resolve an immutable digest for $ImageTag."
}

$ImageReference = "$AcrLoginServer/$ImageRepository@$ImageDigest"
Write-Host "Immutable image: $ImageReference"
```

Record the repository, tag, and digest. The agent definition must use
`$ImageReference`, not the mutable tag.

## 9. Grant ACR pull permission to the project identity

The resource ID below matches the Foundry project resource shape used by the
existing deployment guide. If the project uses a different Azure resource type,
obtain its managed-identity principal ID from the Azure portal.

```powershell
$ProjectResourceId = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.MachineLearningServices/workspaces/$ProjectName"
$ProjectPrincipalId = az resource show --ids $ProjectResourceId --query identity.principalId -o tsv

if (-not $ProjectPrincipalId) {
    throw "Project managed-identity principal ID was not found."
}

az role assignment create `
  --assignee-object-id $ProjectPrincipalId `
  --assignee-principal-type ServicePrincipal `
  --role "AcrPull" `
  --scope $AcrScope
```

Verify the assignment:

```powershell
az role assignment list `
  --assignee-object-id $ProjectPrincipalId `
  --scope $AcrScope `
  --query "[].{role:roleDefinitionName,scope:scope}" -o table
```

## 10. Build the hosted-agent definition

The Sol-only Standard profile shown below matches the controlled V1 comparison
profile. Replace the model deployment with an approved deployment available in
the target project.

```powershell
$Definition = @{
    kind = "hosted"
    image = $ImageReference
    cpu = "1"
    memory = "2Gi"
    container_protocol_versions = @(
        @{ protocol = "invocations"; version = "1.0.0" }
    )
    environment_variables = @{
        AZURE_AI_MODEL_DEPLOYMENT_NAME = $ModelDeployment
        LLM_REASONING_EFFORT = "low"
        LLM_MAX_TOKENS = "16384"
        ENABLE_SEMANTIC_AUDIT = "false"
        CATALOG_MODE = $CatalogMode
        MAX_DATAPOINTS_PER_BATCH = "15"
        MAX_CONCURRENT_TOPICS = "9"
        VALIDATION_FAILURE_POLICY = "review"
        ENABLE_FACT_INVENTORY = "false"
        ENABLE_TARGETED_SEMANTIC_AUDIT = "false"
        CONTAINER_TAG = $ImageTag
        PROMPT_VERSION = $PromptVersion
    }
}
```

Do not add `FOUNDRY_PROJECT_ENDPOINT` or
`APPLICATIONINSIGHTS_CONNECTION_STRING`; the platform injects them.

## 11. Register the agent or deploy a new version

```powershell
$Token = az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv
if (-not $Token) { throw "Unable to obtain a Foundry access token." }

$Headers = @{
    Authorization = "Bearer $Token"
    "Content-Type" = "application/json"
    "Foundry-Features" = "HostedAgents=V1Preview"
}

$AgentGetUri = "$BaseUrl/agents/$AgentName`?api-version=v1"
$AgentExists = $false
try {
    $null = Invoke-RestMethod -Method Get -Uri $AgentGetUri -Headers $Headers
    $AgentExists = $true
} catch {
    if ($_.Exception.Response.StatusCode.value__ -ne 404) { throw }
}

if ($AgentExists) {
    $DeploymentUri = "$BaseUrl/agents/$AgentName`?api-version=v1"
    $DeploymentBody = @{ definition = $Definition } | ConvertTo-Json -Depth 20
    Write-Host "Deploying a new version of $AgentName."
} else {
    $DeploymentUri = "$BaseUrl/agents?api-version=v1"
    $DeploymentBody = @{ name = $AgentName; definition = $Definition } | ConvertTo-Json -Depth 20
    Write-Host "Creating $AgentName."
}

$DeploymentResponse = Invoke-RestMethod `
  -Method Post `
  -Uri $DeploymentUri `
  -Headers $Headers `
  -Body $DeploymentBody

$DeploymentResponse | ConvertTo-Json -Depth 20
```

Do not save the access token in the release record.

## 12. Obtain the agent identity and grant model roles

The platform creates an identity for the agent version. Inspect the creation
response or the agent identity shown in the Foundry portal, then set:

```powershell
$AgentIdentityObjectId = "<AGENT_IDENTITY_OBJECT_ID>"
```

Grant the required data-plane roles:

```powershell
az role assignment create `
  --assignee-object-id $AgentIdentityObjectId `
  --assignee-principal-type ServicePrincipal `
  --role "53ca6127-db72-4b80-b1b0-d745d6d5456d" `
  --scope $AccountScope

az role assignment create `
  --assignee-object-id $AgentIdentityObjectId `
  --assignee-principal-type ServicePrincipal `
  --role "Cognitive Services OpenAI User" `
  --scope $AccountScope
```

Verify both assignments:

```powershell
az role assignment list `
  --assignee-object-id $AgentIdentityObjectId `
  --scope $AccountScope `
  --query "[].{role:roleDefinitionName,scope:scope}" -o table
```

Role propagation can take several minutes. Do not weaken the role scope to work
around propagation delay.

## 13. Poll until the agent version is active

Refresh the token before polling:

```powershell
$Token = az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv
$Headers.Authorization = "Bearer $Token"

do {
    $AgentState = Invoke-RestMethod -Method Get -Uri $AgentGetUri -Headers $Headers
    $Status = $AgentState.versions.latest.status
    Write-Host "Agent status: $Status"
    if ($Status -eq "failed") {
        $AgentState | ConvertTo-Json -Depth 20
        throw "Agent provisioning failed."
    }
    if ($Status -ne "active") { Start-Sleep -Seconds 15 }
} until ($Status -eq "active")
```

Record the active agent version and UTC timestamp.

## 14. Prepare sanitized smoke-test inputs

Create two approved, non-sensitive markdown files:

```text
smoke-company.md
smoke-market.md
```

Build the request:

```powershell
$CompanyPayload = Get-Content .\smoke-company.md -Raw
$MarketPayload = Get-Content .\smoke-market.md -Raw
$RequestId = "deployment-smoke-$(Get-Date -Format 'yyyyMMdd-HHmmss')"

$InvocationBody = @{
    input = @{
        request_id = $RequestId
        country = "SGP"
        company_payload = $CompanyPayload
        market_payload = $MarketPayload
        datapoints_catalog = @()
    }
} | ConvertTo-Json -Depth 20

$InvocationBody | Set-Content .\request.json -Encoding utf8
```

An empty `datapoints_catalog` selects the validated catalog packaged in the
container.

## 15. Invoke the hosted agent

```powershell
$Token = az account get-access-token --resource "https://ai.azure.com" --query accessToken -o tsv
$InvocationUri = "$BaseUrl/agents/$AgentName/endpoint/protocols/invocations?api-version=v1"

curl.exe -N -X POST $InvocationUri `
  -H "Authorization: Bearer $Token" `
  -H "Content-Type: application/json" `
  -H "Foundry-Features: HostedAgents=V1Preview" `
  --data-binary "@request.json" `
  --output response.sse
```

The stream must contain `status`, `batch_complete`, provisional `row`, and final
`done` events. An `error` event is terminal for the invocation.

## 16. Validate the authoritative result

Parse the final SSE event:

```powershell
$Events = Get-Content .\response.sse | ForEach-Object {
    if ($_.StartsWith("data: ")) {
        $_.Substring(6) | ConvertFrom-Json
    }
}

$TerminalError = $Events | Where-Object type -eq "error" | Select-Object -Last 1
if ($TerminalError) {
    throw "Invocation returned an error event: $($TerminalError.message)"
}

$DoneEvent = $Events | Where-Object type -eq "done" | Select-Object -Last 1
if (-not $DoneEvent) { throw "No authoritative done event was returned." }

$Result = $DoneEvent.result
if ($Result.status -ne "completed") {
    throw "Expected completed status; found $($Result.status)."
}
if ($Result.report.total_datapoints -ne 160) {
    throw "Expected total_datapoints=160; found $($Result.report.total_datapoints)."
}
if ($Result.report.rows_returned -ne 160) {
    throw "Expected rows_returned=160; found $($Result.report.rows_returned)."
}

$ResultKeys = @($Result.report.rows | ForEach-Object { $_.comparison_key })
if (@($ResultKeys | Sort-Object -Unique).Count -ne 160) {
    throw "The final report does not contain 160 unique comparison keys."
}

$RequiredMetadata = @(
    "processing_time_ms",
    "total_tokens",
    "batch_telemetry",
    "peak_concurrency",
    "configured_max_concurrency",
    "phase_timings",
    "time_to_first_row_ms",
    "streamed_rows",
    "container_tag",
    "prompt_version",
    "catalog_version"
)
$MissingMetadata = $RequiredMetadata | Where-Object {
    $Result.metadata.PSObject.Properties.Name -notcontains $_
}
if ($MissingMetadata) {
    throw "Missing execution metadata: $($MissingMetadata -join ', ')"
}

Write-Host "Deployment smoke test passed for request $RequestId."
Write-Host "Rows: $($Result.report.rows_returned)"
Write-Host "Batches: $($Result.metadata.batches_processed)"
Write-Host "Peak concurrency: $($Result.metadata.peak_concurrency)"
Write-Host "Processing time (ms): $($Result.metadata.processing_time_ms)"
Write-Host "Total tokens: $($Result.metadata.total_tokens)"
```

`validation_status=passed` confirms structural validation only. It is not
evidence of factual approval.

## 17. Retain release evidence

Record only sanitized evidence:

- Repository branch and commit.
- ACR repository, unique tag, and immutable digest.
- Agent name, version, active status, and deployment time.
- Model deployment and reasoning profile.
- Catalog mode and version.
- Batch size and configured/observed concurrency.
- Prompt and container versions.
- Test-suite result and smoke-test request ID.
- Final row count, validation summary, telemetry presence, latency, and tokens.
- Prior known-good version and rollback digest.

Do not retain bearer tokens or unapproved Company/Market payloads.

## 18. Roll back when acceptance fails

Set the prior approved image and profile:

```powershell
$RollbackImageReference = "<ACR_LOGIN_SERVER>/benefits-review@<PRIOR_SHA256_DIGEST>"
$Definition.image = $RollbackImageReference
$Definition.environment_variables.CONTAINER_TAG = "<PRIOR_CONTAINER_TAG>"
$Definition.environment_variables.PROMPT_VERSION = "<PRIOR_PROMPT_VERSION>"
$Definition.environment_variables.CATALOG_MODE = "<PRIOR_CATALOG_MODE>"

$RollbackBody = @{ definition = $Definition } | ConvertTo-Json -Depth 20
$RollbackResponse = Invoke-RestMethod `
  -Method Post `
  -Uri "$BaseUrl/agents/$AgentName`?api-version=v1" `
  -Headers $Headers `
  -Body $RollbackBody

$RollbackResponse | ConvertTo-Json -Depth 20
```

Repeat steps 12 through 16 for the rollback version. Do not roll back only the
catalog or environment variables; image, catalog, prompt, and profile form one
release unit.

## 19. Troubleshooting

| Symptom | Check |
| --- | --- |
| Agent remains `creating` | Verify immutable digest, Linux/AMD64 image, ACR network access, and `AcrPull` on the project identity. |
| Model inference is denied | Verify both data-plane roles on the agent identity and allow time for propagation. |
| `preview_feature_required` | Include `Foundry-Features: HostedAgents=V1Preview` on every agent API call. |
| GPT-5 rejects sampling parameters | Keep reasoning-model routing enabled; do not force unsupported temperature or `top_p`. |
| No final `done` event | Inspect terminal `error`, client timeout, request ID, and approved application telemetry. |
| Fewer than 160 rows | Inspect catalog loading, omitted-key retry, parser losses, placeholders, and final validation diagnostics. |
| Cost is `null` | Configure approved current rates and `PRICING_SOURCE`; null does not mean zero. |

## 20. Completion criteria

Deployment is operationally accepted only when:

- The immutable image digest is recorded.
- The hosted-agent version is `active`.
- ACR and model-inference RBAC checks pass.
- The smoke invocation ends with `done` and `status=completed`.
- The final report contains 160 unique authoritative keys.
- Required execution telemetry and release traceability are present.
- A tested prior version is available for rollback.

Factual accuracy, completeness, and alignment remain a separate SME-controlled
production gate.

## Related documentation

- [Deployment steps](DEPLOYMENT_STEPS.md)
- [Configuration and handoff guide](CONFIGURATION_GUIDE.md)
- [Singapore GLB V1 team runbook](TEAM_RUNBOOK_SGP_GLB_V1.md)
- [Microsoft Foundry hosted agents](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agents)