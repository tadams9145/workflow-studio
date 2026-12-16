"""Static deployment contract checks. D4 and D5 require the operator's Linux sandbox."""

import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_image_builds_locked_assets_and_runs_only_hosted_studio_as_non_root():
    dockerfile = (ROOT / "Dockerfile").read_text()
    runtime = dockerfile.split(" AS runtime", 1)[1]
    assert "npm ci" in dockerfile
    assert "npm run build" in dockerfile
    assert "uv export --locked" in dockerfile
    assert "uv build --wheel" in dockerfile
    assert "USER 10001:10001" in runtime
    assert 'CMD ["python", "-m", "workflow_studio_server.hosted"]' in runtime
    assert "STUDIO_SIGN_IN_MODE=entra" in runtime
    assert "STUDIO_STORE_MAC_KEY" not in runtime
    assert "build_api_docs.py" in dockerfile
    assert "/studio-ui/dist/api-docs" in runtime
    assert "rm packages/workflow-studio-server/src/workflow_studio_server/server.py" in dockerfile
    assert "STUDIO_UI_DIRECTORY=/app/studio-ui/dist" in runtime
    assert "workflow_studio_server.server" not in runtime
    assert "/apps/" not in runtime


def test_image_builds_the_guides_beside_the_api_reference():
    dockerfile = (ROOT / "Dockerfile").read_text()
    runtime = dockerfile.split(" AS runtime", 1)[1]
    build = [line for line in dockerfile.splitlines() if "scripts/build_guides.py" in line]
    # One line copies the builder in and one runs it. The image holds no other document the
    # guides link to, so it says so; the tests and the gate check those links on the tree.
    assert any(line.startswith("COPY scripts/build_guides.py") for line in build)
    assert any("--output /guides --skip-repository-links" in line for line in build)
    assert "COPY docs/guides docs/guides" in dockerfile
    assert "COPY --from=wheels /guides /app/studio-ui/dist/guides" in runtime


def test_container_auth_is_single_tenant_and_ingress_fails_closed():
    template = (ROOT / "deploy/main.bicep").read_text()
    assert "@secure()\nparam storeMacKey string\n" in template
    assert "@secure()\nparam entraClientSecret string = ''" in template
    assert "var hasEntraClientSecret = !empty(entraClientSecret)" in template
    assert (
        """... (hasEntraClientSecret ? [
          { name: 'entra-client-secret', value: entraClientSecret }
        ] : [])"""
        in template
    )
    assert (
        """... (hasEntraClientSecret ? {
            clientSecretSettingName: 'entra-client-secret'
          } : {})"""
        in template
    )
    assert "minReplicas: 1" in template
    assert "maxReplicas: 1" in template
    assert "{ name: 'Host', value: publicHost }" in template
    assert template.count("httpGet: healthRequest") == 3
    assert (
        """ingress: {
        external: true
        targetPort: 8080
        transport: 'http'
        allowInsecure: false
        ipSecurityRestrictions: ingressRestrictions
      }"""
        in template
    )
    assert "param allowedIpRanges array = []" in template
    assert (
        """var ingressRanges = empty(allowedIpRanges) ? [
  '192.0.2.1/32' // TEST-NET-1
] : allowedIpRanges
var ingressRestrictions = [for (range, index) in ingressRanges: {
  name: 'allow-${index}'
  ipAddressRange: range
  action: 'Allow'
}]"""
        in template
    )
    assert "requireAuthentication" not in template
    assert "periodSeconds: 12, failureThreshold: 10" in template
    assert "unauthenticatedClientAction: 'RedirectToLoginPage'" in template
    assert "requireHttps: true" in template
    assert "excludedPaths: [\n        '/healthz'\n      ]" in template
    assert (
        "openIdIssuer: uri(environment().authentication.loginEndpoint, '${tenantId}/v2.0')"
        in template
    )
    assert "allowedApplications" not in template
    assert "${registry.properties.loginServer}/${imageRepositoryAndDigest}" in template
    assert "reference(" not in template


def resource_types(template, *, existing=False):
    declaration = r"^resource \w+ '([^'@]+)@[^']+'( existing)? ="
    return {
        kind for kind, mode in re.findall(declaration, template, re.M) if bool(mode) == existing
    }


def test_shared_resources_and_registry_role_have_separate_templates():
    main = (ROOT / "deploy/main.bicep").read_text()
    assert resource_types(main) == {
        "Microsoft.App/containerApps",
        "Microsoft.App/containerApps/authConfigs",
    }
    shared_types = {
        "Microsoft.ContainerRegistry/registries",
        "Microsoft.OperationalInsights/workspaces",
        "Microsoft.App/managedEnvironments",
        "Microsoft.ManagedIdentity/userAssignedIdentities",
    }
    assert resource_types(main, existing=True) == shared_types

    foundation = (ROOT / "deploy/foundation.bicep").read_text()
    assert resource_types(foundation) == shared_types | {"Microsoft.Insights/diagnosticSettings"}
    assert "destination: 'azure-monitor'" in foundation
    assert "scope: environment" in foundation
    assert "workspaceId: workspace.id" in foundation
    for category in ("ContainerAppConsoleLogs", "ContainerAppSystemLogs"):
        assert f"category: '{category}'" in foundation
    for template in (main, foundation):
        assert "listKeys(" not in template
        assert "sharedKey" not in template

    roles = (ROOT / "deploy/registry-pull-role.bicep").read_text()
    assert resource_types(roles) == {"Microsoft.Authorization/roleAssignments"}
    assert "scope: registry" in roles
    assert "principalId: pullIdentity.properties.principalId" in roles
    assert "principalType: 'ServicePrincipal'" in roles
    assert "roleDefinitionId: acrPullRoleId" in roles


def test_context_uses_a_source_allowlist():
    ignore = (ROOT / ".dockerignore").read_text().splitlines()
    assert ignore[0] == "**"
    assert "!packages/workflow-studio-server/src/workflow_studio_server/**/*.py" in ignore
    assert "!packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/**/*.json" in ignore
    assert "!studio-ui/src/**/*.tsx" in ignore
    for excluded in (
        "!apps",
        "!packages",
        "!scripts",
        "!workflow_studio_server",
        "!studio-ui",
        "!studio-ui/src",
    ):
        assert excluded not in ignore
    assert "**/.npmrc" in ignore
    assert "**/.dockerignore" in ignore
    assert "!apps/finance-review-desk/backend/**" not in ignore
    assert "**/.env*" in ignore
    assert "**/*.pem" in ignore
    assert "**/*.py[cod]" in ignore


def _matches_context_pattern(pattern, path, *, recursive_minimum):
    if not pattern:
        return not path
    if pattern[0] == "**":
        minimum = recursive_minimum if len(pattern) > 1 else 0
        return any(
            _matches_context_pattern(pattern[1:], path[i:], recursive_minimum=recursive_minimum)
            for i in range(minimum, len(path) + 1)
        )
    return (
        bool(path)
        and fnmatchcase(path[0], pattern[0])
        and _matches_context_pattern(pattern[1:], path[1:], recursive_minimum=recursive_minimum)
    )


def _included_in_context(path, rules, *, recursive_minimum):
    parts = PurePosixPath(path).parts
    included = True
    for rule in rules:
        if not rule or rule.startswith("#"):
            continue
        negated = rule.startswith("!")
        pattern = PurePosixPath(rule.removeprefix("!").strip("/")).parts
        if any(
            _matches_context_pattern(pattern, parts[:i], recursive_minimum=recursive_minimum)
            for i in range(1, len(parts) + 1)
        ):
            included = negated
    return included


def test_image_context_includes_package_data_and_excludes_source_of_truth():
    rules = (ROOT / ".dockerignore").read_text().splitlines()
    sdk = "packages/workflow-studio-sdk/src/workflow_studio_sdk"
    required = {
        f"{sdk}/certified_types.json",
        f"{sdk}/py.typed",
        "scripts/build_api_docs.py",
        "scripts/build_guides.py",
        "packages/workflow-studio-client/package.json",
        "studio-ui/package.json",
        "studio-ui/package-lock.json",
        "studio-ui/index.html",
        "studio-ui/tsconfig.json",
        "studio-ui/vite.config.ts",
    }
    for directory, pattern in (
        (f"{sdk}/templates", "*"),
        ("docs/guides", "*.md"),
        ("studio-ui/src", "*"),
        ("packages/workflow-studio-client/src", "*.ts"),
        (sdk, "*.py"),
        ("packages/workflow-studio-server/src/workflow_studio_server", "*.py"),
    ):
        required.update(
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / directory).rglob(pattern)
            if path.is_file()
        )
    assert not sorted(path for path in required if not (ROOT / path).is_file())
    # Exercise both root and nested exclusions even in a clone with no private files.
    protected = [
        "source-of-truth/AZURE_INVENTORY.md",
        "source-of-truth/nested/example.json",
        "source-of-truth/notes.md",
    ]
    # The Azure CLI 2.94 ACR uploader requires a directory in patterns such as
    # src/**/*.py. Docker also matches src/module.py with the same pattern.
    for recursive_minimum in (0, 1):
        assert not sorted(
            path
            for path in required
            if not _included_in_context(path, rules, recursive_minimum=recursive_minimum)
        )
        assert not [
            path
            for path in protected
            if _included_in_context(path, rules, recursive_minimum=recursive_minimum)
        ]
    assert rules[-1] == "source-of-truth"


def test_vm_handoff_checks_real_host_and_requires_closed_auth_readback_before_opening():
    runbook = (ROOT / "deploy/sandbox-validation.md").read_text()
    assert "git get-tar-commit-id" in runbook
    assert "git archive --format=tar" in runbook
    assert "source-of-truth" in runbook
    assert '--output none "$context"' in runbook
    assert "Get-FileHash -Algorithm SHA256" in runbook
    assert "--publish 127.0.0.1:18080:8080" in runbook
    assert runbook.count("--header 'Host: localhost'") == 2
    assert "--env STUDIO_SIGN_IN_MODE=local" in runbook
    assert "storeMacKey = $macKey" in runbook
    assert "$parameters.entraClientSecret = $entraSecret" in runbook
    assert "What-if returned no full Azure resource ID" in runbook
    assert "--result-format ResourceIdOnly" in runbook
    assert "--no-pretty-print" in runbook
    assert "az deployment group what-if" in runbook
    assert "az deployment group create" in runbook
    assert runbook.count("--parameters '@-'") == 2
    assert "az bicep build --file" in runbook
    assert "Get-AzResourceGroupDeploymentWhatIfResult" not in runbook
    assert (
        """$allowedIds = @(
    $expectedAppId
    "$expectedAppId/authConfigs/current"
)"""
        in runbook
    )
    assert "$change.ResourceId -notin $allowedIds" in runbook
    assert "configuration.ingress" in runbook
    assert "$appReadback.ingress.ipSecurityRestrictions" in runbook
    assert "'192.0.2.1/32'" in runbook
    assert "requireAuthentication" not in runbook
    assert "Out-File -LiteralPath $evidencePath -NoClobber" in runbook
    assert runbook.index("allowedIpRanges = @()") < runbook.index("$auth = az rest")
    assert runbook.index("$auth = az rest") < runbook.index("$parameters.allowedIpRanges = $ranges")
    assert "$target -cnotin @('dev', 'uat')" in runbook
    assert "az acr build" in runbook
    assert "'^[a-f0-9]{64}$'" in runbook
    assert "## 5. D4" in runbook
    assert "Wait for the selected revision to become healthy" in runbook
    assert "curl.exe --disable" in runbook
    assert "## 6. D5" in runbook
    for role in ("Developer", "Analyst", "RuleOwner", "ReleaseOwner", "Requester", "Reviewer"):
        assert role in runbook
    assert "Never combine ReleaseOwner with Developer, Analyst or RuleOwner" in runbook
    assert "Schedule later UAT deployments with the owner and testers" in runbook
    assert "Every deployment or restart clears the selected app's data" in runbook
    _assert_selected_app_teardown(runbook)
    assert not re.search(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", runbook, re.I)
    assert not re.search(r"\b[a-z0-9.-]+\.(azurecr\.io|azurecontainerapps\.io)\b", runbook, re.I)


def _assert_selected_app_teardown(runbook):
    commands = re.sub(r"[\\`]\r?\n[ \t]*", " ", runbook)
    assert "az group delete" not in commands.lower()
    assert not re.search(r"\bRemove-Az\w*", commands, re.I)
    deletes = re.findall(r"\baz(?:[ \t]+[\w-]+)+?[ \t]+delete\b[^\n;|]*", commands, re.I)
    assert deletes == [
        "az containerapp delete --ids $expectedAppId --yes --only-show-errors --output none 2>$null"
    ]


@pytest.mark.parametrize(
    "extra",
    ["$null = az group delete", "& az resource delete", "Remove-AzContainerRegistry"],
)
def test_teardown_check_rejects_additional_deletions(extra):
    runbook = (ROOT / "deploy/sandbox-validation.md").read_text()
    _assert_selected_app_teardown(runbook)
    with pytest.raises(AssertionError):
        _assert_selected_app_teardown(runbook + "\n" + extra)


def test_native_azure_commands_keep_operator_values_out_of_console_diagnostics():
    runbook = (ROOT / "deploy/sandbox-validation.md").read_text()
    blocks = re.findall(r"^```(bash|powershell)\n(.*?)^```$", runbook, re.M | re.S)
    assert blocks
    for language, block in blocks:
        folded = re.sub(r"[\\`]\r?\n[ \t]*", " ", block)
        for line in folded.splitlines():
            if re.search(r"\baz [a-z]+ ", line):
                assert "--only-show-errors" in line
                assert ("2>/dev/null" if language == "bash" else "2>$null") in line


def test_each_sandbox_rollout_requires_a_fresh_app_selection():
    runbook = (ROOT / "deploy/sandbox-validation.md").read_text()
    blocks = re.findall(r"^```powershell\n(.*?)^```$", runbook, re.M | re.S)
    setup = next(block for block in blocks if "function Confirm-ScopedWhatIf" in block)
    rollout = next(block for block in blocks if "$d4 = 'pending'" in block)
    assert setup.index("$deploymentSelected = $false") < setup.index("$target = Read-Host")
    assert setup.index("$PSVersionTable.PSVersion -lt [version]'7.4'") < setup.index(
        "az account show"
    )
    assert "[guid]::NewGuid()" in setup
    assert setup.rstrip().endswith("$deploymentSelected = $true")
    assert rollout.index("if (!$deploymentSelected)") < rollout.index(
        "$deploymentSelected = $false"
    )
    assert rollout.index("$deploymentSelected = $false") < rollout.index(
        "Invoke-SelectedDeployment"
    )
