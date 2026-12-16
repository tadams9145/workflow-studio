# What costs money, by environment

The deployment is **not priced**. This repository includes no price list. Prepare a monthly estimate for each environment from the compiled templates and current regional rates before provisioning. Include fixed resources, log ingestion, retention and network traffic. Confirm the budget, expiry and cost owner.

## Development

| Resource | Size | Notes |
|---|---|---|
| Container environments | 1 | Workload profiles; consumption; joined to no network while `sandboxShape` is true |
| `studio` | 1 CPU, 2Gi, 1 replica | Always on: minimum and maximum are both one |
| `broker` | 0.5 CPU, 1Gi, 1 replica | Shares the environment |
| `mock-source` | 0.25 CPU, 0.5Gi, 1 replica | Switched off until lane 9A merges |
| Jobs | 2, at 0.5 CPU and 1Gi | Billed for run time only: `migrate` and `rotate-key` |
| PostgreSQL | Burstable, Standard_B1ms, 32 GB | 14 days of point-in-time backups, no high availability |
| Registry | Basic | Public endpoint with sign-in |
| Key vault | 1 standard, 90 days soft delete | Holds the named secrets only |
| Private endpoints | 0 in the sandbox shape; 2 after its subnet arrives | Database and key vault |
| Log workspace and Application Insights | 1 each | Pay as you go, 30 days, the anchor table 365 |
| Alert rules | 17 alert rules, 1 action group | Each rule is billed by how often it is evaluated |
| Signing vault | 1, in the pipeline's own group | One key. Shared by every environment's release |

## Test

| Resource | Size | Notes |
|---|---|---|
| Container environments | 2 | One for `studio` and the jobs, one for `broker` and the mock; both joined to the customer's network |
| `studio` | 1, 2Gi, 1 replica | |
| `broker` | 0.5 CPU, 1Gi, 1 to 2 replicas | |
| `mock-source` | 0.25 CPU, 0.5Gi, 1 replica | Switched off until lane 9A merges |
| Jobs | 2, at 0.5 CPU and 1Gi | Run time only |
| PostgreSQL | GeneralPurpose, Standard_D2ds_v5, 64 GB | 14 days of backups, no high availability |
| Registry | Premium | Private endpoint |
| Key vault | 1 standard | Private endpoint |
| Private endpoints | 3 | Database, key vault, registry |
| Log workspace and Application Insights | 1 each | |
| Alert rules | 17 alert rules, 1 action group | |

## Production

The target. Unconfirmed until the customer names a landing zone (IN-02). Nothing is created from it.

| Resource | Size | Notes |
|---|---|---|
| Container environments | 2 | Both internal only, in a spoke network |
| `studio` | 1, 2Gi, 1 replica | |
| `broker` | 0.5 CPU, 1Gi, 1 to 2 replicas | |
| Jobs | 2, at 0.5 CPU and 1Gi | Run time only |
| PostgreSQL | GeneralPurpose, Standard_D2ds_v5, 64 GB | The largest fixed cost with the gateway |
| Registry | Premium | Private endpoint |
| Key vault | 1 standard | Private endpoint |
| Private endpoints | 3 | Database, key vault, registry |
| API Management | `Premium`, 1 unit, internal mode | The tier is an assumption, not priced (`POINTS-TO-CHECK.md` row 16) |
| Virtual network, 4 subnets, 4 security groups, a route table, a peering | | The hub firewall and the web application firewall are the customer's |
| Log workspace and Application Insights | 1 each | |
| Alert rules | 17 alert rules, 1 action group | |

## What to price, and where

Fill each row from the vendor's price list in the region (East US 2, IN-01) with a stated date, and keep the sheet beside this file. The rows that dominate are the database, the registry's premium tier, the private endpoints, and in production the gateway. The 17 alert rules and the log volume are small until proved otherwise. The estimate is wanted before anything is created in test (`07` section 12).
