# Managed deployment prerequisites

## Target verification

The checks below require the authorized target environment. Use the [Azure setup instructions](../../docs/AZURE-SETUP.md) to verify ownership, delivery and networking before requesting a change.

## People and the customer's side

| Needed | From | Blocks |
|---|---|---|
| A project in the customer's Azure DevOps, with a repository, a managed agent pool and a package feed | Platform and DevOps | The pipeline part of PC-02; PC-16; everything that runs the pipeline files |
| One service connection for each environment, each with its own federated identity, limited to that environment's resource group and the subnets it joins. Test's and production's made by the platform team before the first pass (ID-11) | Platform and DevOps | Every deployment |
| One variable group for each environment, holding the names in `pipelines/README.md`: identifiers and names, no secret | The operator, from the first pass's outputs | Every deployment |
| An approval check on the Azure DevOps environments `test` and `production`, naming the delivery lead's group | Platform and DevOps | The named approvals of section 10 |
| The platform team's work from `platform-team-input-list.md`: three subnets with their security groups, delegation and attachment to the outbound gateway; a private-endpoint choice (Option A or B); the missing name zones; the agents' one outbound address | Customer platform team | Development outside the sandbox's shape, and test (PC-19) |
| Resource groups for development, test and the pipeline's own resources; the removal dates extended | Platform team | Wave 8 |
| The second pass's four written requests, each sent as an attached file (`second-pass-requests.md`) | Administrator; database Entra administrator; platform team; identity team | Every environment's access |
| The registration's changes for development and for test (ID-12) | Identity team | PC-08 in a deployed environment |
| A production landing zone, and the choice of front door (IN-01 to IN-03) | Customer | Every production file here |
| The named key ring secret, made once with the marker value, before pass 2 (`second-pass-requests.md` section 0); and the named source secret if a source needs one | An administrator, once; the source's owner | `access.bicep`, which fails closed without it |
| The tool choices recorded in `pipelines/README.md` (`cosign`, `trivy`, `docker`), and the copy by `cosign copy` | Owner, through the lead (WK-08) | The sign, scan and promotion steps |

## Tools and the agents

| Needed | For |
|---|---|
| The Bicep compiler, to compile every template and read the result | The compiled half of PC-15; every point in `POINTS-TO-CHECK.md` that says "compiled" |
| An Azure subscription and resource group where a preview may be run (`what-if`), by a person with the go-ahead in the session | The preview guard, and the points that a preview shows |
| On the agents: `docker`, `cosign`, `trivy`, `az` with the container apps extension, `python3`, `uv`, Node 24 and a browser (the gate needs the last three) | Every stage in `release-stages.yml` |
| A path from the agents to a vulnerability database for `trivy`, for example a mirror inside the network | The scan. The agents sit in an isolated network |
| A path from the agents to the registries, Azure management, the package feed, the signing vault and each environment's front door | Push, sign, copy, deploy, smoke |
| The public half of the image-signing key, committed under `pipelines/signing/` (`signing/README.md`) | Every verification: with no key committed the pipeline stops on purpose |
| The customer's price list for the region, with a date | `COST-INVENTORY.md` |

## Checks that only a hosted environment can take

| Check | What it needs |
|---|---|
| PC-02, pipeline part | The project above, and a run of the gate with these stages after it |
| PC-15, compiled | Bicep; the same assertions read over the compiled templates, as the plan words it |
| PC-16 | The pipeline reaching development with no manual step and no stored secret; an unsigned or altered image refused; the smoke check passing as the pipeline's own identity |
| The 31 platform assumptions | Vendor documentation and a compiled template, one by one: `POINTS-TO-CHECK.md`. Rows 6 and 11 and 16 go to the owner if they fail |
| The cost estimate | A price list and the compiled templates: `COST-INVENTORY.md` |
| PC-19 | Environments, people with the roles, the second pass done, and for test the mock |
| PC-24 | A deployed Studio through the pipeline, and an exported client project |
| The alerts | The queries run against real tables once workloads emit the names in `telemetry-names.json` |
| The database roles script | A database server and an administrator's elevated session |
| The gateway's policy | A gateway in a network, which only production has |
| A restore, rehearsed | Test, with the runbook |

## Application dependencies

Confirm that the approved image contains Studio, the broker and both jobs. Set the broker command to `python -m workflow_studio_server.broker.service --host 0.0.0.0 --port 8080`. Verify telemetry names and key-ring settings against live configuration. Confirm the internal mock source separately for development.

## Release controls

1. Keep `releaseStages` disabled in `azure-pipelines.yml` until the service connections, approvals and variable groups for `pipelines/release-stages.yml` are verified.
2. The bare pytest run collects `deploy/tests`. Compare its total with `scripts/gate_baseline.json` and investigate any difference.
3. Record the results of [the integration checks](../../docs/TESTING.md) and the reviewed image digests in the approved release record. Confirm signing, migration, key management and source settings with their owners.

## The mock source: what development and test wait on

Studio and broker share one digest from the production target. The image excludes the local fixture and synthetic corpus. The release owner must verify a separate mock source for development and test.

**What the templates do now.** `development.json` and `test.json` declare no source. The broker has none and answers every real read `unavailable`, which is honest; a source pointed at something that is not there would report ready, because readiness calls no source, and fail every read. `check-sources` (in `pipelines/templates/arm-deploy.yml`, before every preview and deploy of the applications template) refuses the fixture, a source with no address and no mock deployed, the mock switched on with no image in the release, and live data outside production.

**What development can and cannot claim meanwhile.** Development can claim the deployment, the smoke check and any journey that reads no source. It cannot claim a pricing journey, or PC-19's pricing part, and it does not claim a source-backed run, until the mock is on. That is the honest state, not a failure.

**Mock contract.** Its image-descriptor key is `mockSource` and its repository `workflow-studio-mock-source`. It listens on `0.0.0.0:8080`. An unauthenticated internal `GET /healthz` is its health check, and all fourteen reads are `GET` under `/v1/`, each answer carrying `X-Source-Data: synthetic`. `modules/mock-source.bicep` already has that port and that health path, an internal-only ingress and no secret.

**Every input the two stages need before the switch is turned.** Each is one item, with the one that owns it.

| # | Input | Owner |
|---|---|---|
| 1 | The image: `Dockerfile.mock-source`, target `mock-source`, independent of Studio and the broker, installing hash-checked wheels. Its offline build passes `--build-context mock_source_wheels=<approved cache>` and `--build-arg MOCK_SOURCE_OFFLINE=1`. Verify a matching digest | Build owner |
| 2 | A slot for it in the release: built from that recipe, scanned, pushed to development's registry and **signed** with the same key, and recorded in the release record as `mockSource`. It is not the production target and is not qualified by the production check | Build owner |
| 3 | Its promotion: development, then test, by digest with its signature. It is **never copied to production**: the production registry never holds it, and production's templates are never given it | Release owner |
| 4 | `shared.deployMockSource: true` in `development.json` and `test.json`. One switch for all three passes: the identity (first pass), its pull right (the second pass, below), and the application (third) | Release owner |
| 5 | `applications.sources`: one `pricing` source, `http-contract`, data `synthetic`, in the same edit as item 4 | The lead |
| 6 | The second pass: `mockSourcePrincipalId`, the mock's identity, passed to `access.bicep` so that it can pull its image (`second-pass-requests.md`, section 1) | The administrator, asked once the first pass has made it |
| 7 | Its internal address: by default `https://<the mock app>.<the broker environment's internal domain>` (in development's one environment, with the `internal` label), or an explicit `sourceUrls` identifier. Only `https` is accepted | The first pass makes it; the operator may override it |
| 8 | The network: the broker reaches the mock inside its own container environment, in test on the broker subnet. Nothing outside reaches it | Network owner |
| 9 | `check-sources` passes, which it does only when items 2, 4 and 5 are present together | Release owner |

The slot is **disabled**. `buildMockSource` is `false` and `shared.deployMockSource` is `false` by default. Qualify the image with `scripts/check_mock_source_image.py --image-id <id>`. Require the exact qualified digest, a component scan and a signature for development's registry only. The mock must be a different artifact from Studio's. For production, `eligible-images` omits the mock from image checks, promotion and deployment. Verify the live path through a synthetic request before recording success.

## Production's live source: stops at start until a credential provider exists

`parameters/production.json` declares the one `pricing` source as the contract adapter with live data, and an address passed in at deployment. That is the intended deployment and it is correct. The broker service, as it now is, refuses to start a live source because this build has no credential provider for either way a live read would be signed in (the broker's identity, or the integration layer's client credentials). So a broker built from exactly that file stops at start, and a production revision of it would not become healthy.

- **That is the right outcome.** The refusal is the service's, it names the setting and holds no address, and no endpoint is called to make it. Tests build the service from the production file and show the stop, and show that a synthetic source still builds in the production profile, which is what test uses.
- **In production, relabelling the source synthetic is not a workaround.** The service names the missing credential provider and asks the operator to keep the source's actual data mark. Synthetic sources are for development and test only. In production the pipeline refuses a synthetic source (`check-sources`: production reads no synthetic data).
- **What lifts it** is a credential provider, which is the owner's decision under SE-05 and the integration layer's own answer. Until then, production does not claim readiness, and the go-live checklist's line on live reads stays open.
- No stage here deploys production before a landing zone is named, so this blocks nothing that could otherwise run today.

## A first hosted run, in order

1. Compile all templates, run [acceptance checks](../../docs/TESTING.md) and review the platform assumptions.
2. Reconcile the target network and permissions with platform owners. Confirm costs and roll-back plans.
3. Verify the signed images. Follow the [deployment sequence](../../docs/AZURE-SETUP.md) for foundation, access, jobs and services.
4. Verify the independent release and review roles, synthetic journeys and recovery before extending access.
