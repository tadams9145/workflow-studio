# Standalone SQLite sandbox validation on Windows

This optional procedure is for a separately authorized, disposable tester app. For the managed PostgreSQL environment follow [Azure setup](../docs/AZURE-SETUP.md).

The dev and UAT apps share one registry, container environment, pull identity and sign-in registration. Each has one replica, a separate signing key and its own SQLite data. **Every deployment or restart clears the selected app's data.** Use synthetic data, the scripted model and fixture sources. Keep vendor tracing off.

Deploy to dev first. Schedule later UAT deployments with the owner and testers after role holders check the build in dev. On the first rollout, UAT can take D4 with closed ingress as soon as dev passes D4. Complete dev D5 before opening UAT.

## 1. Transfer the reviewed source

Use a reviewed full commit SHA that passed the release gate. Transfer both archives through the approved channel and communicate the SHA and checksums separately. The build archive includes only build inputs at the reviewed SHA. It excludes `source-of-truth/`, Git history and local files.

```bash
set -euo pipefail
expected_sha='<gated full commit SHA>'
test "$(git rev-parse HEAD)" = "$expected_sha"
test -z "$(git status --porcelain)"
mkdir -p .demo-tmp/windows-transfer
git archive --format=tar --output=.demo-tmp/windows-transfer/studio-build.tar "$expected_sha" -- \
  Dockerfile .dockerignore pyproject.toml uv.lock scripts/build_api_docs.py \
  apps/finance-review-desk/backend/pyproject.toml \
  packages/workflow-studio-sdk packages/workflow-studio-server/pyproject.toml packages/workflow-studio-server/README.md \
  packages/workflow-studio-client/package.json packages/workflow-studio-client/src \
  workflow_studio_server studio-ui/package.json studio-ui/package-lock.json studio-ui/index.html \
  studio-ui/tsconfig.json studio-ui/vite.config.ts studio-ui/src
test "$(git get-tar-commit-id < .demo-tmp/windows-transfer/studio-build.tar)" = "$expected_sha"
git archive --format=zip --output=.demo-tmp/windows-transfer/studio-deploy.zip "$expected_sha" -- deploy
shasum -a 256 .demo-tmp/windows-transfer/studio-{build.tar,deploy.zip}
```

Use fresh staging directories. In PowerShell, verify the separately supplied hashes before extraction.

```powershell
foreach ($archive in @('studio-build.tar', 'studio-deploy.zip')) {
    $expectedHash = Read-Host 'Enter the independently supplied SHA-256 for the next archive'
    if ((Get-FileHash -Algorithm SHA256 $archive).Hash -ine $expectedHash) { throw 'Transfer checksum failed' }
}
Expand-Archive studio-deploy.zip -DestinationPath studio-deploy
```

Use an approved Linux machine or WSL2 and stage the build context on its Linux filesystem.

```bash
set -euo pipefail
expected_sha='<gated full commit SHA>'
expected_hash='<verified build archive SHA-256>'
archive='<absolute Linux path to studio-build.tar>'
printf '%s  %s\n' "${expected_hash,,}" "$archive" | sha256sum --check
test "$(git get-tar-commit-id < "$archive")" = "$expected_sha"
context=$(mktemp -d)
tar -xf "$archive" -C "$context"
test ! -e "$context/source-of-truth"
test ! -e "$context/.git"
```

## 2. Optional local container check

Use an approved Linux engine and the staged build context.

```bash
image="workflow-studio:${expected_sha}"
docker build --platform linux/amd64 --tag "$image" "$context"
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}} {{.Config.User}}' "$image"
docker run --rm --entrypoint id "$image" -u
docker run --rm --entrypoint id "$image" -g
```

Both numeric IDs must be `10001`. Run the image in the foreground on an operator-approved isolated engine. Check that port 18080 is free, or choose a free loopback port and use it in both terminals. The first terminal creates a disposable key with an approved host Python 3.12 installation and passes its variable name to Docker. Keep shell tracing disabled and use status-only inspection.

```bash
(
  set -euo pipefail
  set +x
  STUDIO_STORE_MAC_KEY="$(python3.12 -c 'import secrets; print(secrets.token_hex(32))')"
  export STUDIO_STORE_MAC_KEY
  docker run --rm --name studio-local-check \
    --publish 127.0.0.1:18080:8080 --env STUDIO_STORE_MAC_KEY \
    --env STUDIO_ALLOWED_HOSTS=localhost \
    --env STUDIO_PUBLIC_BASE_URL=https://localhost "$image"
)
```

Use a second Linux terminal for status checks while the container is running.

```bash
set -euo pipefail
base='http://localhost:18080'
curl --fail --silent --show-error --retry 15 --retry-all-errors --retry-delay 1 \
  --header 'Host: localhost' --max-time 2 --output /dev/null --write-out 'healthz %{http_code}\n' "$base/healthz"
for path in / /api/session; do
  code=$(curl --silent --show-error --header 'Host: localhost' --max-time 2 \
    --output /dev/null --write-out '%{http_code}' "$base$path")
  printf '%s %s\n' "$path" "$code"
  test "$code" = 401
done
```

Stop the foreground command with Ctrl+C. Verify the owned container and loopback listener are gone, then check that the image refuses local sign-in on its configured nonloopback address.

```bash
test -z "$(docker ps -aq --filter 'name=^/studio-local-check$')"
if curl --silent --max-time 2 --output /dev/null http://localhost:18080/healthz; then
  echo 'The local loopback listener is still responding' >&2
  exit 1
fi
if docker run --rm --env STUDIO_SIGN_IN_MODE=local "$image"; then
  echo 'The image accepted nonloopback local sign-in' >&2
  exit 1
fi
```

Confirm the last command printed the explicit nonloopback local-mode refusal. Record the refusal, loopback status codes, image ID, UID/GID and verified cleanup. The hosted D4 check follows the registry build.

## 3. Confirm authorization and build in the registry

Obtain the owner's go-ahead. The owner tells the customer's security contact about the reported network policy exception, corporate-only access, tester use and synthetic data before addresses go to testers or an administrator is asked for anything further.

The registration owners enable ID tokens, require assignment, grant sign-in consent and set both callbacks. Each callback is the app's HTTPS origin plus `/.auth/login/aad/callback`. Assign the six roles Developer, Analyst, RuleOwner, ReleaseOwner, Requester and Reviewer. Never combine ReleaseOwner with Developer, Analyst or RuleOwner. For two people, assign Analyst, RuleOwner, Developer and Reviewer to one, and ReleaseOwner and Requester to the other. Request Auditor and the application roles WorkflowCaller and BrokerCaller for the next wave. Arrange a check with an unassigned identity.

In the Linux shell, authenticate using the approved operator profile. Supply the approved subscription, registry and repository at the keyboard. Build with the staged context and independently read back the digest for the SHA tag.

```bash
set -euo pipefail
set +x
export AZURE_LOGGING_ENABLE_LOG_FILE=false AZURE_CORE_COLLECT_TELEMETRY=false
read -r -p 'Approved subscription: ' subscription
read -r -p 'Sandbox registry: ' registry
read -r -p 'Approved image repository: ' repo
az acr build --subscription "$subscription" --registry "$registry" \
  --platform linux/amd64 --image "$repo:$expected_sha" --no-logs --only-show-errors --output none "$context" 2>/dev/null || {
    echo 'Registry build failed. Inspect it in the approved operator channel.' >&2
    exit 1
  }
digest=$(az acr repository show --subscription "$subscription" --name "$registry" \
  --image "$repo:$expected_sha" --query digest --only-show-errors --output tsv 2>/dev/null) || {
    echo 'Registry digest readback failed.' >&2
    exit 1
  }
digestHex=${digest#sha256:}
test "$digest" = "sha256:$digestHex"
printf '%s\n' "$digestHex" | grep -Eq '^[a-f0-9]{64}$'
printf 'Gated SHA %s image digest %s\n' "$expected_sha" "$digest"
```

## 4. Select and preview one app

Use the Windows VM's PowerShell and Azure CLI with Bicep. Authenticate the CLI to the approved tenant. Enter inputs at the keyboard and reconcile them privately with the approved sandbox inventory. Confirm the existing environment sends logs to the named workspace through diagnostic settings and the existing identity already has AcrPull on the sandbox registry. Run the PowerShell blocks in the same PowerShell 7.4+ session.

Ordinary app deployments use `main.bicep` and reuse the four shared resources. For an explicitly authorized fresh environment elsewhere, preview and apply `foundation.bicep` as a separate operation, then have an administrator run `registry-pull-role.bicep`. Foundation configures Azure Monitor logs without workspace keys. Neither operation is part of a sandbox app update.

```powershell
Set-PSDebug -Off
$ErrorActionPreference = 'Stop'
$deploymentSelected = $false
if ($PSVersionTable.PSVersion -lt [version]'7.4') { throw 'Use PowerShell 7.4 or later' }
$PSNativeCommandUseErrorActionPreference = $true
$env:AZURE_LOGGING_ENABLE_LOG_FILE = 'false'
$env:AZURE_CORE_COLLECT_TELEMETRY = 'false'
$subscription = Read-Host 'Approved subscription ID'
$tenant = Read-Host 'Approved Entra tenant ID'
$group = Read-Host 'Sandbox resource group'
$location = Read-Host 'Sandbox Azure region'
$registry = Read-Host 'Existing sandbox registry name'
$workspace = Read-Host 'Existing sandbox log workspace name'
$environment = Read-Host 'Existing sandbox container environment name'
$identity = Read-Host 'Existing sandbox pull identity name'
$client = Read-Host 'Approved registration client ID'
$expectedSha = Read-Host 'Gated full commit SHA'
$repo = Read-Host 'Verified image repository'
$digest = Read-Host 'Verified image digest'
$devApp = Read-Host 'Approved dev app name'
$uatApp = Read-Host 'Approved UAT app name'
$target = Read-Host 'Which approved app is being deployed? Type dev or uat'
if ($target -cnotin @('dev', 'uat') -or !$devApp -or !$uatApp -or $devApp -ieq $uatApp) {
    throw 'Select a single named app from the distinct dev and UAT app names'
}
if ($expectedSha -cnotmatch '^[a-f0-9]{40}$' -or $digest -cnotmatch '^sha256:[a-f0-9]{64}$' -or
    $repo -cnotmatch '^[a-z0-9]+([._/-][a-z0-9]+)*$') {
    throw 'A verified SHA, repository and digest are required'
}
$app = if ($target -ceq 'dev') { $devApp } else { $uatApp }
$tags = @{} # Supply approved tags at the keyboard.
$evidencePath = Read-Host 'New operator-owned evidence file'
if (!(Test-Path -PathType Container -LiteralPath (Split-Path -Parent $evidencePath)) -or
    (Test-Path -LiteralPath $evidencePath)) { throw 'Choose a fresh evidence file in an existing directory' }

$azContext = az account show --subscription $subscription --only-show-errors --output json 2>$null | ConvertFrom-Json
if ($azContext.id -ne $subscription -or $azContext.tenantId -ne $tenant) {
    throw 'CLI context does not match the approved subscription and tenant'
}
$loginServer = az acr show --subscription $subscription --resource-group $group --name $registry --query loginServer --only-show-errors --output tsv 2>$null
$registryDigest = az acr repository show --subscription $subscription --name $registry --image "${repo}:$expectedSha" --query digest --only-show-errors --output tsv 2>$null
if ($registryDigest -cne $digest) { throw 'Registry digest differs from the approved gated build' }
$imageRepositoryAndDigest = "$repo@$digest"
$imageRef = "$loginServer/$imageRepositoryAndDigest"
$template = (Resolve-Path ./studio-deploy/deploy/main.bicep).Path
$templateJson = Join-Path $PWD ('studio-app-template-' + [guid]::NewGuid().ToString('N') + '.json')
if (Test-Path -LiteralPath $templateJson) { throw 'Choose a fresh template output path' }
az bicep build --file $template --outfile $templateJson --only-show-errors --output none 2>$null

$expectedAppId = "/subscriptions/$subscription/resourceGroups/$group/providers/Microsoft.App/containerApps/$app"
$allowedIds = @(
    $expectedAppId
    "$expectedAppId/authConfigs/current"
)

function ConvertTo-DeploymentInput([hashtable]$parameters) {
    $values = @{}
    foreach ($entry in $parameters.GetEnumerator()) {
        $value = $entry.Value
        if ($value -is [SecureString]) { $value = ConvertFrom-SecureString -SecureString $value -AsPlainText }
        $values[$entry.Key] = @{ value = $value }
    }
    # Pipe directly to the CLI. Keys stay out of command arguments and parameter files.
    ConvertTo-Json -InputObject @{ parameters = $values } -Depth 12 -Compress
}

function Confirm-ScopedWhatIf([string]$name, [hashtable]$parameters) {
    $preview = ConvertTo-DeploymentInput $parameters | az deployment group what-if --subscription $subscription --resource-group $group --name $name --mode Incremental --template-file $templateJson --parameters '@-' --result-format ResourceIdOnly --no-pretty-print --only-show-errors --output json 2>$null | ConvertFrom-Json
    if ($preview.Status -ne 'Succeeded' -or $null -eq $preview.Changes) { throw 'Scoped what-if failed' }
    $changes = @($preview.Changes)
    if ($null -ne $preview.potentialChanges) { $changes += @($preview.potentialChanges) }
    foreach ($entry in $changes) {
        if ($entry.ChangeType -in @('Ignore', 'NoChange')) { continue }
        $property = $entry.PSObject.Properties['FullyQualifiedResourceId']
        if (!$property) { $property = $entry.PSObject.Properties['ResourceId'] }
        if (!$property -or $property.Value -notmatch '^/subscriptions/') {
            throw 'What-if returned no full Azure resource ID'
        }
        $change = [pscustomobject]@{ ResourceId = [string]$property.Value; ChangeType = $entry.ChangeType }
        if ($change.ChangeType -notin @('Create', 'Modify', 'Deploy') -or
            $change.ResourceId -notin $allowedIds) {
            throw 'Unexpected what-if change. Stop and reconcile the scope privately.'
        }
        $kind = if ($change.ResourceId -ieq $expectedAppId) { 'Selected app' } else { 'Selected app sign-in' }
        Write-Host "$kind $($change.ChangeType)"
    }
    if ((Read-Host "Confirm $target app scope and data reset by typing APPROVED") -cne 'APPROVED') {
        throw 'Deployment preview was not approved'
    }
}

function Invoke-SelectedDeployment([string]$phase, [hashtable]$parameters) {
    $name = "studio-$target-$phase-$([DateTime]::UtcNow.ToString('yyyyMMddHHmmss'))"
    Confirm-ScopedWhatIf $name $parameters
    $result = ConvertTo-DeploymentInput $parameters | az deployment group create --subscription $subscription --resource-group $group --name $name --mode Incremental --template-file $templateJson --parameters '@-' --only-show-errors --output json 2>$null | ConvertFrom-Json
    if ($result.properties.provisioningState -ne 'Succeeded' -or $result.properties.outputs.appId.value -ine $expectedAppId) {
        throw 'Deployment did not return the selected app'
    }
    return $result.properties.outputs.publicBaseUrl.value
}
$deploymentSelected = $true
```

## 5. D4 · Read back the closed revision

The deployment first allows only the reserved documentation address. Ingress stays enabled for built-in sign-in. D4 requires the pinned image, one configured replica, a healthy active revision and successful startup and health probes. Review the system and synthetic startup logs privately. D4 can proceed while the registration owners finish their work.

## 6. D5 · Open corporate ranges and check sign-in

Run step 4 before each rollout, including the first rollout to UAT and any later restart of D4. Select the intended app and a fresh evidence file each time. This block consumes that selection once and keeps its per-app signing key in memory through both phases. The sandbox uses ID-token-only sign-in. Leave the optional secret line commented unless explicitly authorized to use secret-based sign-in elsewhere.

At the prompt after D4, confirm that the registration owners have finished, that the network team has confirmed the approved office and remote-access CIDRs and that the app's next data reset is authorized. The change goes through the same scoped what-if.

```powershell
if (!$deploymentSelected) { throw 'Repeat step 4 to select one app and a fresh evidence file' }
$deploymentSelected = $false
$d4 = 'pending'
$d5 = 'pending'
$keyBytes = [System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
try {
    [SecureString]$macKey = ConvertTo-SecureString ([Convert]::ToHexString($keyBytes)) -AsPlainText -Force
    $parameters = @{
        location = $location
        registryName = $registry
        workspaceName = $workspace
        environmentName = $environment
        appName = $app
        pullIdentityName = $identity
        imageRepositoryAndDigest = $imageRepositoryAndDigest
        tenantId = $tenant
        entraClientId = $client
        tags = $tags
        storeMacKey = $macKey
        allowedIpRanges = @()
    }
    # For approved secret-based sign-in only:
    # $entraSecret = Read-Host 'Approved Entra Web client secret' -AsSecureString
    # $parameters.entraClientSecret = $entraSecret
    $publicUrl = Invoke-SelectedDeployment 'closed' $parameters
    $appQuery = '{ingress:properties.configuration.ingress,image:properties.template.containers[0].image,scale:properties.template.scale,latest:properties.latestRevisionName,ready:properties.latestReadyRevisionName}'
    $appReadback = az containerapp show --ids $expectedAppId --query $appQuery --only-show-errors --output json 2>$null | ConvertFrom-Json
    $locked = @($appReadback.ingress.ipSecurityRestrictions)
    if (!$appReadback.ingress.external -or $appReadback.ingress.allowInsecure -or
        $appReadback.ingress.targetPort -ne 8080 -or $appReadback.image -cne $imageRef -or
        $appReadback.scale.minReplicas -ne 1 -or $appReadback.scale.maxReplicas -ne 1 -or
        [uri]$publicUrl -ne [uri]"https://$($appReadback.ingress.fqdn)" -or
        $locked.Count -ne 1 -or $locked[0].ipAddressRange -cne '192.0.2.1/32' -or $locked[0].action -cne 'Allow') {
        throw 'Closed app readback differs from the reviewed settings'
    }
    $revisionQuery = '[?properties.active].{name:name,health:properties.healthState,replicas:properties.replicas}'
    # Wait for the selected revision to become healthy.
    $deadline = [DateTime]::UtcNow.AddMinutes(3)
    do {
        $appReadback = az containerapp show --ids $expectedAppId --query $appQuery --only-show-errors --output json 2>$null | ConvertFrom-Json
        $revisions = @(az containerapp revision list --subscription $subscription --resource-group $group --name $app --query $revisionQuery --only-show-errors --output json 2>$null | ConvertFrom-Json)
        $ready = $appReadback.latest -and $appReadback.latest -ceq $appReadback.ready -and
            $revisions.Count -eq 1 -and $revisions[0].name -ceq $appReadback.latest -and
            $revisions[0].health -ceq 'Healthy' -and $revisions[0].replicas -eq 1
        if ($ready) { break }
        Start-Sleep -Seconds 5
    } while ([DateTime]::UtcNow -lt $deadline)
    if (!$ready) { throw 'Closed revision did not become healthy and ready. Check rollout privately.' }
    $authUri = "https://management.azure.com$expectedAppId/authConfigs/current?api-version=2025-01-01"
    $auth = az rest --method get --uri $authUri --query properties --only-show-errors --output json 2>$null | ConvertFrom-Json
    $provider = $auth.identityProviders.azureActiveDirectory
    $registration = $provider.registration
    if (!$auth.platform.enabled -or !$auth.httpSettings.requireHttps -or !$provider.enabled -or
        $registration.clientId -ne $client -or $registration.openIdIssuer -ine "https://login.microsoftonline.com/$tenant/v2.0" -or
        $auth.globalValidation.redirectToProvider -ne 'azureactivedirectory' -or
        $auth.globalValidation.unauthenticatedClientAction -ne 'RedirectToLoginPage' -or
        @($auth.globalValidation.excludedPaths).Count -ne 1 -or $auth.globalValidation.excludedPaths[0] -cne '/healthz' -or
        $parameters.ContainsKey('entraClientSecret') -ne [bool]$registration.clientSecretSettingName) {
        throw 'Closed sign-in readback differs from the reviewed settings'
    }
    if ((Read-Host 'After checking the selected revision startup and probes privately, type HEALTHY') -cne 'HEALTHY') {
        throw 'D4 startup and probe readback was not confirmed'
    }
    $d4 = 'passed'
    Write-Host "$target D4 passed"
    if ((Read-Host 'After confirming corporate ranges, sign-in readiness and authorization, type OPEN') -ceq 'OPEN') {
        $ranges = @((Read-Host 'Confirmed corporate IPv4 CIDRs, comma separated').Split(',') |
            ForEach-Object { $_.Trim() } | Sort-Object -Unique)
        foreach ($range in $ranges) {
            $parsedAddress = $null
            if ($range -notmatch '^((?:\d{1,3}\.){3}\d{1,3})/([1-9]|[12][0-9]|3[0-2])$' -or
                ![ipaddress]::TryParse($Matches[1], [ref]$parsedAddress)) {
                throw 'Supply only confirmed corporate IPv4 CIDRs with a nonzero prefix'
            }
        }
        $parameters.allowedIpRanges = $ranges
        $publicUrl = Invoke-SelectedDeployment 'corporate' $parameters
        $openRules = @(az containerapp show --ids $expectedAppId --query 'properties.configuration.ingress.ipSecurityRestrictions' --only-show-errors --output json 2>$null | ConvertFrom-Json)
        if ($openRules.Count -ne $ranges.Count -or @($openRules | Where-Object action -cne 'Allow').Count -or
            (Compare-Object $ranges @($openRules.ipAddressRange))) {
            throw 'Open ingress differs from the reviewed allowlist'
        }
        # Use a corporate address without cookies or tokens, before anyone signs in.
        $health = curl.exe --disable --silent --max-time 15 --output NUL --write-out '%{http_code}' "$publicUrl/healthz" 2>$null
        if ($health -cne '200') { throw 'Hosted health check did not return 200' }
        foreach ($path in @('/', '/api/session')) {
            $response = curl.exe --disable --silent --max-time 15 --output NUL --write-out '%{http_code} %{redirect_url}' "$publicUrl$path" 2>$null
            $code, $redirect = $response -split ' ', 2
            $login = [uri]$redirect
            if ($code -cne '302' -or !$login.IsAbsoluteUri -or $login.Scheme -cne 'https' -or
                !(($login.Host -ieq ([uri]$publicUrl).Host -and $login.AbsolutePath -eq '/.auth/login/aad') -or
                  ($login.Host -eq 'login.microsoftonline.com' -and $login.AbsolutePath -eq "/$tenant/oauth2/v2.0/authorize"))) {
                throw 'Anonymous request did not go to the configured sign-in route'
            }
        }
        Write-Host "$target D5 anonymous check passed"
    }
} finally {
    [Array]::Clear($keyBytes, 0, $keyBytes.Length)
    Remove-Variable keyBytes,macKey,entraSecret,parameters -ErrorAction SilentlyContinue
}
```

If the registration is unfinished, leave the app closed and record D4. Resume at an agreed time by running a fresh closed phase and then the corporate phase.

Role holders use their own browser sessions. Run Pricing Review and Supplier Onboarding with synthetic data. As Analyst, build, test and submit the workflow and verify activation is unavailable. Use RuleOwner for rule changes and ReleaseOwner in a separate session for activation. Use Requester and Reviewer to submit and decide requests, then check traces and evidence. The Developer runs the SDK steps locally. Check each role's limits, an unassigned account's denial and sign-out returning the browser to gated access. Verify that a user outside approved ranges is refused. Hand the UAT address and tester guide to approved testers only after these checks.

Record the outcomes by app, using role names only. Set `$d5` to `passed` after all D5 checks succeed. Keep redirect headers and resource identifiers out of evidence.

```powershell
[ordered]@{ target = $target; sourceSha = $expectedSha; digest = $digest; D4 = $d4; D5 = $d5 } |
    ConvertTo-Json | Out-File -LiteralPath $evidencePath -NoClobber
```

## 7. Tear down the selected app

Obtain authorization for one named app. Use the subscription, group and both approved names from step 4. Select the target again and reconcile the readback with the approved app. Removing it also removes its child sign-in settings. Keep the shared resources and image for the other app.

```powershell
$target = Read-Host 'Which approved app is being removed? Type dev or uat'
if ($target -cnotin @('dev', 'uat') -or !$devApp -or !$uatApp -or $devApp -ieq $uatApp) {
    throw 'Select a single named app from the distinct dev and UAT app names'
}
$app = if ($target -ceq 'dev') { $devApp } else { $uatApp }
$expectedAppId = "/subscriptions/$subscription/resourceGroups/$group/providers/Microsoft.App/containerApps/$app"
$actualAppId = az containerapp show --subscription $subscription --resource-group $group --name $app --query id --only-show-errors --output tsv 2>$null
if ($actualAppId -ine $expectedAppId -or (Read-Host 'Confirm removal by typing the approved app name') -cne $app) {
    throw 'App removal was not approved'
}
az containerapp delete --ids $expectedAppId --yes --only-show-errors --output none 2>$null
$remainingIds = @(az containerapp list --subscription $subscription --resource-group $group --query '[].id' --only-show-errors --output json 2>$null | ConvertFrom-Json)
if ($expectedAppId -in $remainingIds) { throw 'Selected app is still present' }
```

Release the owned staging files and optional local image when no longer required. Apply the operator's retention policy to the evidence.
