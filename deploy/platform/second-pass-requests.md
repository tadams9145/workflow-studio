# The second pass: one prerequisite and four written requests

Keep role assignment separate from deployment. Request the grants below after verifying the first pass outputs and named secret prerequisite.

Send each as an **attached file**, never pasted into a message (ID-12). Every value below is a placeholder. The object ids are read from the deployment at the keyboard (`foundation.bicep`'s outputs) and are written nowhere in the repository. A request that is filled in is kept outside the repository and deleted when it is done.

## 0. The named key ring secret (a prerequisite owned by the platform, once)

Every right on the key vault is granted on **one named secret**, never on the vault (SE-04, SE-05). A role can only be scoped to a secret that exists, and the key ring is made later, by `rotate-key`, in pass 3. So the secret is made first, by a person, holding a marker and not a key:

1. An administrator, who holds the right to write secrets on this one vault for this one step and no longer, makes a secret named `<<key-ring-secret-name>>` in `<<key-vault-name>>`. The default name is `studio-key-ring`, which `access.bicep` and `applications.bicep` both take as `keyRingSecretName`.
2. Its value is the fixed marker `uninitialized`. It is not a key, and no key is made by a person: on the very first run `rotate-key` writes the real key ring over the marker, so no person ever sees a key (SE-04).
3. It is made **once**, and never again. Making it again would write a new version over the real key ring. No template and no pipeline makes it, and a test refuses a template that tries.
4. Lane 7E must treat the marker as "no key ring yet": `studio` refuses to start on it, and `rotate-key` replaces it. This is the contract this lane relies on, and it is lane 7E's to build.

If a source must have a secret (SE-05), the owner of that source's route makes it the same way under a different name, `<<source-secret-name>>`, passed as `sourceSecretName`. Its value is never in the repository and never the same secret as the key ring: the template refuses to give the broker the key ring's secret.

Until step 1 is done `access.bicep` fails on the missing secret and grants nothing. That is the intended order: nothing is granted on the vault as a workaround.

## 1. An administrator who may assign roles

Run `deploy/platform/access.bicep` in `<<environment-resource-group>>` with these values, and nothing else:

| Parameter | Value |
|---|---|
| `registryName`, `keyVaultName`, `appInsightsName`, `workspaceName`, `databaseServerName`, `anchorRuleName` | the names the first pass made. `anchorRuleName` is the audit anchor rule, to which `studio` alone is given the right to send |
| `keyRingSecretName`, `sourceSecretName` | the named secrets of section 0. `sourceSecretName` is empty where no source needs one |
| `studioPrincipalId` | `<<studio-principal-id>>` |
| `brokerPrincipalId` | `<<broker-principal-id>>` |
| `migratePrincipalId` | `<<migrate-principal-id>>` |
| `rotateKeyPrincipalId` | `<<rotate-key-principal-id>>` |
| `mockSourcePrincipalId` | `<<mock-source-principal-id>>`, or empty where there is no mock source |
| `pipelinePrincipalId` | `<<pipeline-principal-id>>`: the identity behind this environment's service connection |
| `grantPipelineResourceGroupRole` | `true` in development only |
| `releaseReaderPrincipalIds` | development only: `<<test-pipeline-principal-id>>` and `<<production-pipeline-principal-id>>`, which may read a release's images here and do nothing else |
| `databaseAdministratorGroupObjectId`, `databaseAdministratorGroupName` | `<<database-administrator-group-id>>` and its name: the group that is empty in normal running (ID-10) |

What it grants is the scope in `access.bicep`, and no more: each workload may pull its image, `studio` may read the key ring's secret, and nothing else in the vault, and send telemetry and read its own audit anchors, `rotate-key` may read that one secret and add a version to it, the broker may read its own named source secret if one exists, and the pipeline may push images. It makes two custom roles for that. It creates nothing else.

In development, the same person runs `modules/subnet-join.bicep` at the scope of the resource group that holds the network, if they have authority there. Otherwise that goes to the platform team (section 3).

## 2. The database's Entra administrator

Run `deploy/platform/database-roles.sql` as the group's elevated member, with the five variables named in its head. It makes the application role, which reads and writes rows and cannot change a table, and the migration role, which owns the schema. No password is created. Run it again after any restore that did not keep the two roles.

## 3. The platform team

After the first pass, write each private endpoint's name into its zone. The names are the first pass's `privateEndpointNames` output: `<<database-endpoint-name>>`, `<<key-vault-endpoint-name>>`, `<<registry-endpoint-name>>` where there is one. If you prefer the first pass to register them itself, give the identity that runs it the right to join each zone, and pass the zone's id as `privateDnsZoneIds` (`platform-team-input-list.md` section 5).

## 4. Those who administer the registration

The identity team, or the owners they name (ID-12). One request for the environment's registration:

1. Add the environment's address `<<environment-address>>`: a single-page-application redirect for development and test, and the built-in callback for the two sandbox apps only.
2. Give `BrokerCaller` to `studio`'s managed identity `<<studio-principal-id>>`, and `WorkflowCaller` to the pipeline's identity `<<pipeline-principal-id>>`. These two application roles are for applications only.
3. Assign the people their roles from the owner's list. Nobody holds ReleaseOwner together with Developer, Analyst or RuleOwner (DM-05).
4. Confirm that a managed identity may be given an application role at all, and whether one identity for each person's role may be (ID-16). If not, the smoke check and the broker's sign-in need a separate registration, which is a decision for the owner (`07-INFRASTRUCTURE.md` section 7, "An application role for a managed identity").

## What the four have in common

Record who approved each request and when in the private change record. Never include secret values.
