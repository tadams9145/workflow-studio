# Managed platform templates

Start with the [VM deployment sequence](../../docs/AZURE-SETUP.md). Review the [31 assumptions](POINTS-TO-CHECK.md) against the target environment. Local compilation alone cannot establish policy, network access or identity grants.

## What is here

| File | Pass | What it is |
|---|---|---|
| `platform-team-input-list.md` | Before the first | **The first deliverable.** What the customer's platform team must add: subnets, security-group rules, private names. Sent as an attached file |
| `foundation.bicep` and `modules/` | 1 | Monitoring, registry, key vault, PostgreSQL, identities, container environments, private endpoints |
| `access.bicep`, `modules/subnet-join.bicep`, `database-roles.sql`, `second-pass-requests.md` | 2 | Role assignments only; the two database roles; the four written requests. Run by people who may grant access |
| `applications.bicep` and `modules/` | 3 | `studio`, `broker`, the two jobs, the mock source (switched off), the alerts |
| `pipeline-signing.bicep` | Apart from every environment | The vault and the key that signs images |
| `production-network.bicep`, `modules/api-management.bicep`, `production-gateway.bicep`, `policies/` | Production only | The target network, the gateway and its policy. They create nothing until a landing zone is named, and no entry for development or test uses them |
| `parameters/{development,test,production}.json` | | One file for each environment: **sizes and switches only**, in sections. `pipelines/scripts/pipeline_support.py parameters` turns a section into the parameter file a template takes |
| `setting-names.json`, `telemetry-names.json` | | Every setting and every event name a template uses, in one place each |
| `audit-anchors.md` | 1 and 2 | The audit anchor stream (C-11, C-21): the custom table, its rule, its two roles, the three settings, and what is not checked. |
| `POINTS-TO-CHECK.md`, `COST-INVENTORY.md`, `HOSTED-PREREQUISITES.md` | | What is unproved, what costs money (not priced), and what waits on a hosted environment and on people |

The separate [SQLite sandbox](../sandbox-validation.md) has its own entry points. Do not use them for the managed PostgreSQL deployment.

## Names

Check current names in `setting-names.json` before changing a parameter. The runtime reads `STUDIO_ALLOWED_HOSTS`, `STUDIO_SIGN_IN_MODE` and `STUDIO_STORE_MAC_KEY_FILE`. Compare the alerts in `telemetry-names.json` with events received in the target workspace.

## Job and pipeline contracts

The production image runs `python -m workflow_studio_server.platform_jobs`. The migration command is `migrate`. It uses the dedicated Entra role and verifies the schema number. The key job runs `initialize` and only replaces the named secret's `uninitialized` marker. Repeating initialization preserves a valid ring. An authorized rotation uses an explicit job command override with `rotate --expected-version VERSION` and retains earlier keys. Require an exclusive environment lock across every job invocation. Key Vault has no atomic version condition for this write. After an uncertain outcome reconcile the latest version, reload consumers and verify signed history before proceeding. Never log a secret or start overlapping jobs.

The [pipeline instructions](../../pipelines/README.md) cover disposable PostgreSQL tests and the two read-only checks. Studio and broker use plain `/healthz` for liveness and `/healthz?probe=ready` for readiness. A healthy service can still lack a working source. Check the separately built mock on port 8080 and run a synthetic end-to-end case. Templates compile locally. Image and hosted verification remain outstanding.

## Key vault roles: one named secret each, never the vault

Every right on the key vault (`studio` reads the key ring, `rotate-key` reads it and adds a version, the broker reads its own source secret if one exists) is granted on one **named secret**, and nothing is granted on the vault itself. A test holds that: no role of a key-vault data kind may be scoped to the vault, the two secrets are looked up by name under the one vault, and no template declares a secret.

The order works because the key ring's secret is a **prerequisite owned by the platform**, made once by an administrator holding only a marker value, before pass 2 (`second-pass-requests.md`, section 0). Pass 2 looks it up with `existing`, so if it is missing the deployment fails and grants nothing. `rotate-key` then writes the real key ring over the marker in pass 3, and no person sees a key. Lane 7E must treat the marker as "no ring yet". The finding and its history are in `POINTS-TO-CHECK.md`.

## What the tests hold

`deploy/tests/` reads every file as text: no network, no identifier, no secret, nothing declared that is the platform team's, no public network access written as a literal, purge protection everywhere, probes on every application, an address limit on `studio`'s ingress and none open on `broker` or the mock, no mock or synthetic source or provisional certification in production, no image by tag, every setting name from one file, the preview guard before every deployment, the order of a deployment, and no stored credential in a pipeline file. This is check PC-15 as far as source text can take it, and the pipeline part of PC-02 and PC-16 as far as a file can show.

```sh
.venv/bin/python -m pytest deploy/tests -q
```

Review the [hosted prerequisites](HOSTED-PREREQUISITES.md) before any environment change.
