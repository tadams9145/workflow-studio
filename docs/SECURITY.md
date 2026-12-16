# Least privilege checklist

Use existing company processes and named role holders. A sandbox grant supplies no authority in the company tenant. The VM session starts with offline checks only.

| Principal | Intended access | How to verify |
|---|---|---|
| Platform operator | Approved resource scope and change window, network owner coordination | Review incremental preview and resource ownership before applying. Separate network changes from application rollout. |
| Identity administrator | Provision the API, SPA, consent, app roles and approved callers | Check issuer, audience, redirect, tenant, assignment, roles and delegated scope with independent accounts. Check no-role refusal. |
| Access administrator | Scoped role assignment and custom role definition authority | Inspect deploy/platform/access.bicep and actual inherited grants. Contributor alone cannot perform all grants. |
| Studio managed identity | Pull its runtime, connect as application database role, read one secret, call broker, deliver to one data collection rule and read the anchor table | Confirm runtime DML, denied schema creation, allowed anchor query and no data from a populated unrelated table. A filtered query may return HTTP 200 and zero rows. |
| Migration identity | Own the application schema and run migrations | Validate principal object ID in PostgreSQL and second execution with unchanged schema and migration count. |
| Key job identity | Read and write only the named key-ring secret | Check an operator-created first marker, serialized initialization, safe replay, version precondition and prior-key verification after rotation. |
| Broker identity | Internal service and only configured synthetic source or separately approved model endpoint | Match caller to Studio principal. Confirm managed identity audience and data policy. No provider keys in Studio. |
| Mock source | Internal synthetic data only | Check external ingress disabled. No real source credentials. |
| Workflow caller | Application role plus explicit Studio workflow registration and appropriate business scope | Exercise approved and returned results, duplicate submit, out-of-scope refusal and unregistered refusal. A caller cannot review. |
| Analyst, developer, release owner, requester, reviewer, auditor | Distinct functions in the server role table | Require an independent activator and reviewer. Test human login and reassignment independently. |
| Build and release identities | Only approved feed, registry, signing and deployment privileges | Confirm trigger behavior, federation, digest and per-workload pull. Omit broad grants from any manual rehearsal. |

For the platform owner, review Microsoft.App, Microsoft.ContainerRegistry, Microsoft.DBforPostgreSQL, Microsoft.Insights, Microsoft.KeyVault, Microsoft.ManagedIdentity, Microsoft.Network and Microsoft.OperationalInsights. Check Microsoft.AlertsManagement for the Application Insights default anomaly rule. Temporary package storage and the optional separate model experiment used Microsoft.Storage and Microsoft.CognitiveServices in the rehearsal. Register providers only through the authorized owner. Verify resource-specific privileges separately.

The anchor reader needs the query action and table data read with the table restriction. Confirm the actual assignment condition and test it with data. No one should paste access tokens, keys, private configuration, app IDs or connection documents into a chat or patch.

Use the [security register and procedures](security/README.md) for test scope and the [operations runbooks](runbooks/README.md) for incident response. Treat prior test dates as historical context. Record target evidence privately.
