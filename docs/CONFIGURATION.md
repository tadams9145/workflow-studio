# Configure Workflow Studio

## Local development

Run `make dev` or `make demo` from a clean development shell. They launch the [local server](../packages/workflow-studio-server/src/workflow_studio_server/server.py) with the built UI, temporary SQLite, fixture sign-in, a scripted model and a new in-memory signing key. The only typical override is `PORT`. The targets reject a database URL or a hosted profile or sign-in mode and clear inherited store key settings for the disposable server. They set `BROKER_MODEL_ADAPTER=scripted` even if the shell selects a gateway. Use the same scripted setting when running the local server directly.

For [retained local work](../CONTRIBUTING.md#local-workspaces), configure one stable external key provider before first use. Keep it for every reopen. The [key reader](../packages/workflow-studio-server/src/workflow_studio_server/row_auth.py) accepts a key or key ring, directly through `STUDIO_STORE_MAC_KEY` or by absolute path through `STUDIO_STORE_MAC_KEY_FILE`. The file must be a regular file with no symlink. Keep it private and outside Git. Preserve the matching anchor journal. A replacement key alone cannot verify old rows.

## Hosted settings

[Hosted startup](../packages/workflow-studio-server/src/workflow_studio_server/hosted.py) and the [profile checks](../packages/workflow-studio-server/src/workflow_studio_server/profiles.py) validate these settings. The service operator supplies them through the approved environment. Keep personal shell settings separate from the managed service.

| Setting | Meaning and owner |
|---|---|
| `STUDIO_PROFILE`, `STUDIO_SIGN_IN_MODE` | Development and local sign-in are defaults. Local sign-in requires loopback. Identity owners distinguish platform `entra-token` from the separate `entra` header mode. Production requires `entra-token`. |
| `STUDIO_PUBLIC_BASE_URL`, `STUDIO_ALLOWED_HOSTS` | Platform supplies one public HTTPS origin with no path and exact comma-separated host names including the public host. Hosted sign-in defaults the host list to the public host. |
| `STUDIO_ENTRA_TENANT_ID`, `STUDIO_ENTRA_API_AUDIENCE`, `STUDIO_ENTRA_API_SCOPE`, `STUDIO_ENTRA_SPA_CLIENT_ID` | Identity owners confirm tenant, API audience, delegated scope and browser registration for token sign-in. |
| `STUDIO_DATABASE_URL`, `STUDIO_DATABASE_AUTH` | SQLite is the local default. The DBA supplies a dedicated passwordless PostgreSQL endpoint with `entra` authentication for production. Never combine a URL with `STUDIO_DATABASE`. |
| `STUDIO_STORE_MAC_KEY_FILE` | Platform mounts the named key ring. Keep the direct key setting unset. Use the controlled job for rotation. |
| `STUDIO_BROKER`, `STUDIO_BROKER_AUDIENCE` | The default is `inprocess`. Platform and broker owners must agree on the service address and audience for the remote broker. |
| `STUDIO_TELEMETRY` | Off by default. Production requires `azure-monitor`. Operations owns the separate audit anchor path. |
| `STUDIO_UI_DIRECTORY` | Hosted startup defaults to the checkout UI build. The image must point to its packaged UI. Local Make commands explicitly serve `studio-ui/dist`. |

## Prepare configuration without copying cloud state

Run from the verified checkout in an isolated shell. Both commands with no output directory use fictional inputs and make no Azure calls.

```bash
.venv/bin/python -m pipelines.scripts.platform_plan --target sandbox
.venv/bin/python -m pipelines.scripts.platform_plan --target vm
```

For review files use a new private folder outside the repository.

```bash
umask 077
review=$(mktemp -d "$HOME/plan-XXXXXXXX")
.venv/bin/python -m pipelines.scripts.platform_plan --target vm --out "$review/example"
```

Treat the generated examples as schemas only. Use the stages below. Use vm for a company private network after confirming the existing resource owners. The VM shape needs networkResourceGroupName, virtualNetworkName, studioSubnetName and endpointSubnetName. Confirm the approved IPv4 allowlist for web ingress separately.

- Foundation uses the approved subscription, group, location, prefix and network. Check for preexisting managed assets. Read back the actual outputs with ARM value wrappers and independently verify identities, endpoints, naming and networks.
- Access takes verified foundation outputs. A pipeline principal can receive push permissions. For a manual rehearsal leave it empty and disable the resource-group grant. Inspect the generated document and the real pipeline settings separately.
- Applications require dedicated database name, API and SPA client IDs, delegated scope, broker audience, ingress list, alert recipients and verified digest references. Broker requests use the resource URI. Check the emitted token audience independently against the broker validator. Use object IDs when assigning permissions and client IDs when selecting a managed identity.
- Keep the mock internal, scripted models on development only, and source data synthetic. Use the same profile in all previews and actual passes. An empty list of adapters cannot serve the pricing journey. Leave tracing to external providers off.
- Use Entra database authentication and verified TLS. Studio needs its named key file, telemetry settings, workspace customer ID, immutable DCR ID and ingestion endpoint. Never put the ring or a password in parameters, logs or chat.
- Development-only role applications and uncertified examples are limited to controlled synthetic exercises. Establish named human identities and real sign-off independently before any business use.

The parameter generator checks shape and consistency. It cannot prove permissions, network paths, signed artifacts or a successful deployment. Keep all release switches off in the handoff.

## Prepare a private input after authorization

The operator keeps files outside the checkout and any synced directory. Only use approved settings for one tenant at a time. Never include tokens, private keys, connection passwords or source records. Use the example's **shape** and replace all sample values. Set INPUT to an absolute private JSON path, TARGET to sandbox or vm, and NEW to an unused private output folder for each stage.

```bash
.venv/bin/python -m pipelines.scripts.platform_plan --target "$TARGET" --input "$INPUT" --phase foundation --out "$NEW"
```

1. For **foundation**, supply only target, subscription, group, location, prefix and network. The prefix starts with a letter and uses 4–12 lowercase letters or digits. Names derive from it. Confirm availability, resource group, quotas, provider support and permitted region. Network is empty for sandbox. For vm it contains networkResourceGroupName, virtualNetworkName, studioSubnetName and endpointSubnetName. Coordinate private DNS and subnet rights outside this plan.
2. For **access**, add the exact foundation deployment's `properties.outputs` map under `outputs`. Keep the ARM value wrappers. Check the subscription, group, location, names, network, identity paths and client versus principal IDs against independent readback. A match to the generated context alone cannot authenticate an export. The checker assumes standard public Azure host suffixes and a direct data collection rule endpoint. Stop on a different naming or networking contract. Do not substitute sample outputs.
3. For **all**, **jobs** and **services**, add the application object. Use the dedicated product database name, actual API and SPA client IDs, delegated scope, broker audience, reviewed IPv4 CIDRs, approved alert recipients and the two verified repository digest references. Check the issuer and audience independently. Omit `--phase` to validate all five files together. The combined applications phase is for preview only.

The [generator](../pipelines/scripts/platform_plan.py) uses the pipeline's parameter builder and development synthetic source checks. Its documents are for **offline review**. The existing pipeline reads its own environment files and identifier groups. In particular, its development defaults select the sandbox shape and a broader pipeline grant. Compare all values before any authorized use. The VM network changes and the narrower permissions need explicit reconciliation. Never upload these files into the repository, paste them into a prompt or assume a pipeline consumed them. The tool cannot verify a signature, DNS resolution, a role assignment or ARM policy.
