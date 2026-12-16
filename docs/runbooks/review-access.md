# Review access

Runbook R-07 · Independent validation pending (PC-18)

## When to use this

- Once before go-live: the go-live checklist asks that scope grants, calling applications and role assignments were reviewed once, and that the build team has no standing access to test or production.
- Again at the interval the owner sets. The plan sets none, so the owner decides it before go-live, and until then the review is taken before go-live and after any incident (R-06).
- After a person leaves, or a calling application is retired.

The review compares what access exists with what the design says should exist. It finds; it does not remove. Removals are made by the party that owns each system.

## Who does it

- **A reviewer who holds none of the access under review.** The delivery lead names them. A person who holds a role must not review that role's holders, and the operator who has just-in-time elevation must not review the elevations.
- **The release owner,** a person, supplies the Studio's lists.
- **The identity team** supplies the sign-in registration's assignments.
- **The platform team and the administrators** supply the roles on the resource groups, the vaults and the registries, and the pipeline's service connections.
- **The owner** accepts or rejects each difference.
- A build session never reviews its own access.

## Before you start

- The owner has given the go-ahead, and the environment is named at the keyboard.
- The reviewer has the design's list of who may hold what: the [role and access requirements](../SECURITY.md), the service identities, and the owner's list of people for each role (`DM-05`).
- Each list is supplied as names of roles, counts and the dates things were granted. No identifier of a person, an application or a resource is written into the review: a person is "the person who holds the analyst role", and the owner's list says who that is.
- Where the operations record is kept is known. It is outside this repository, because it names people.

## Steps

1. **Studio: scope grants.** List every grant of scope to a person or a calling application: for pricing, the divisions. Each must have a reason in the audit record, and a person with a role and no scope for a type sees none of that type's requests.
2. **Studio: calling applications.** List each registered application, the workflows it may use and its scope for each type. Each must be in use. An application not seen for the owner's period is removed.
3. **Studio: blocks.** List every block and its reason. A block that is no longer needed is lifted by a release owner. A block that nobody remembers is asked about.
4. **Studio: rehearsal applications and provisional certification.** Outside development there must be none. A provisional certification record may exist in test only.
5. **Registration: role assignments.** For each of the seven roles for people and the two for applications, list who holds it. Check that nobody holds ReleaseOwner together with Developer, Analyst or RuleOwner, and that nobody holds Developer together with ReleaseOwner. `BrokerCaller` is held by `studio`'s identity only. `WorkflowCaller` is held by the pipeline's smoke identity and by registered applications only. People who have left hold nothing.
6. **Platform: standing access.** List who holds the contributor role, or anything wider, on each resource group, who can push to each registry, who can change a revision, and who can administer each key vault, including the vault that holds the image-signing key. In test and production only the pipeline's identity may push or change a revision. The build team's access to development ends when test goes live, and it never exists in test or production (`ID-11`).
7. **Platform: the database's administrator group** is empty in normal running and filled only through just-in-time elevation. List who was elevated, when and why, and the use of the break-glass account, if any. Each use has a reason and a date, and none is open.
8. **Pipeline: service connections and approvers.** Each environment has a connection with its own federated identity, limited to that environment's resource group and the subnets it joins. List who may approve test and production. The approver must not be the person who started the release.
9. **Compare and decide.** For each difference between what exists and what the design says, write: what it is, by role and kind; whether it is a fault or an accepted exception; and who removes it. Take each to the owner.
10. **Check the removals.** After the owners of each system have acted, read the same lists again and confirm the differences are gone. Repeat until they are, or the owner has accepted them in writing.

## Check it worked

- Every list was read, in the same review, by the same reviewer.
- No person holds a releasing role and an authoring role together.
- Nobody on the build team holds standing access to test or production.
- Each remaining difference is an exception the owner has accepted, and is written down with its reason.
- The reviewer held none of the access under review.

## Stop conditions

- A list cannot be supplied, or is supplied with identifiers that the review would have to write down.
- Someone holds both a releasing and a building role.
- Someone other than the pipeline can push to the registry in test or production, or an identity holds a role the design does not give it.
- A break-glass use has no reason, or is still open.
- A step would have the reviewer change an assignment, a block or a grant themselves.

## What to record

- The date, the environment, the reviewer by role, and who supplied each list.
- For each list: the count read, the count of differences, and what was decided for each, by kind and role.
- Which differences the owner accepted, with the reason, and when each will be reviewed again.
- Which removals were made, by whom (by role), and the date the lists were read again.
- Where the operations record holds the review's detail.
