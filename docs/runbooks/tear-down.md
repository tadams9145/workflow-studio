# Tear down

Runbook R-08 · Independent validation pending (PC-18)

## When to use this

- **One of the two sandbox apps is removed.** When development and test have passed check PC-19, they take over the names "dev" and "UAT", and the owner says when each sandbox app is removed. This runbook removes only what the sandbox created.
- **An environment is removed,** because it is finished, or because it must be made again. A container environment cannot join a network after it is created, so development is created again when its subnet arrives.
- **The pilot ends,** and the owner decides what is kept.

It does not cover a resource group that the customer removes on its own date. Both groups the program can use carry a removal date in February 2027 and are the customer's to remove. Everything is created from templates, so a move is a fresh deployment and not a copy (`IN-01`).

## Who does it

- **The owner decides** what is removed and what is kept, by name, before anything is.
- **The operator** removes what the program created, through the pipeline for Release 1 environments and by hand for the sandbox apps, after reading a preview.
- **The administrators** remove role assignments. **The registration's owners** remove addresses and role assignments from the sign-in registration. **The platform team** removes anything on the network side. The operator must not do any of these, and cannot.
- Nobody removes anything the program did not create. A build session must not remove anything.

## Before you start

- The owner has given the go-ahead for this environment, and the resource group is named at the keyboard.
- A list of what is to be removed, by name, with who created each thing. For a Release 1 environment, the pipeline's record and the template's own list. For a sandbox app, the sandbox's records of what it created. What is not on the list is not removed.
- The owner has decided, in writing, what happens to the data. A database cannot be restored from after its server is removed, unless the platform keeps its backups, which this runbook does not assume. The monitoring workspace holds the audit anchors, which last only as long as the workspace does, and the audit chain is never deleted by the retention task (`DA-04`). Whether either is kept is the owner's decision.
- The two sandbox apps hold synthetic data only and lose it on removal, as they do on a restart.

## Steps

1. **Write the list,** by name, from the records, with who created each thing. Compare it with what is in the resource group now. Write down anything that is in the group and not on the list, and leave it alone.
2. **Take the owner's decision on the data,** and on the monitoring workspace, in writing.
3. **Preview the removal** and read it. It must list exactly the things on the list and nothing else. A removal is a change like any other: if the preview names anything outside the named resource group or anything not on the list, stop.

**To remove one sandbox app**

4. **Remove the app that is named,** and its own sign-in settings, and nothing else. The other app, if it is still there, keeps running. Read that it is still healthy.
5. **Ask the registration's owners** to remove the removed app's address from the registration, as one written request sent as an attached file (`ID-12`). Do not ask for the other app's address to go.
6. **If both apps are gone and the owner ends the sandbox,** the shared things in the next section stay until the owner decides about each one, and each is removed by the party that owns it.

**To remove a Release 1 environment, in reverse order of creation**

7. **Third pass first.** Stop the pipeline's deployments to the environment. Remove the applications, the two jobs and the alerts. Ask the DevOps administrators to remove the environment's service connection.
8. **Second pass.** Administrators remove the role assignments the roles template made. The registration's owners remove the environment's address and its role assignments. The database's roles go with the server.
9. **First pass.** Remove the private endpoints, the container environments, the database, the key vault, the registry and the managed identities, each by name from the list, each after its own preview. The key vault is soft-deleted and its protection period is left to run. This runbook purges nothing, because purging is what protection exists to prevent.
10. **Read the group back.** List what remains. Only things that the program did not create remain. The platform team removes the names it wrote into its zones.

## Check it worked

- The preview named exactly the list. What was removed is what was on it.
- The other sandbox app, if one remains, is healthy, and every shared thing in the next section still exists.
- The registration no longer lists a removed app's address, and the role assignments of a removed environment are gone.
- Nothing outside the named resource group changed, and the customer's network is exactly as it was.
- The key vault is soft-deleted and its protection period is running. Nothing was purged.

## Stop conditions

- The preview names anything not on the list, or anything the program did not create.
- A step would remove something in the next section.
- The owner has not decided what happens to the data, or to the monitoring workspace.
- The removal needs the resource group to be deleted. It never is.
- A removal is refused by protection on a vault, a lock or a policy. Leave the thing, and take it to the owner. Do not try another way.
- The operator is asked to remove a role assignment, an address or anything on the customer's network. Those belong to others.

## What to record

- The list, by name, and who created each thing, and the owner's decision on the data.
- The preview as read, and that it matched the list.
- What was removed, by whom, by role, and when, and the requests that went to the registration's owners and the administrators.
- What remains, and who owns it.
- The date the key vault's protection period ends.

## Never removed by this runbook

These are shared, granted by someone else, or belong to someone else. Removing any is a separate decision of the owner, carried out by the party that owns it.

- **The pull identity** that both sandbox apps use, and **its role assignment**, which an administrator granted. Removing one app does not remove them.
- **The container environment** the two sandbox apps share, and **the log workspace** beside it.
- **The registry**, and **the image** in it, which both sandbox apps run.
- **A role assignment** of any kind, and **an address or a role on the sign-in registration**. Others make and remove these.
- **The resource group.** It holds other things, among them the customer's network.
- **The network**: virtual networks, subnets, security groups, name zones, the outbound gateway and the build agents. They are the platform team's (`IN-10`).
- **The Finance AI pilot's own workloads,** which are neither changed nor used (`DM-02`).
- **A key vault's contents,** by purging. The protection period runs out on its own.
- **Anything the program did not create.**
