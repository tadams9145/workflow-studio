# Security procedures for a deployed environment

11 December 2026 · Lane 8C · For the tests in `test-register.md` that a deployed environment alone can prove

Most of the security tests run in the gate, offline, on synthetic data. These nine cannot: they prove something about an environment that has been deployed, such as how its ingress is set, which identities hold which roles, or what happens after a restore. Each is written here as a procedure that a named person follows and records.

They are design review and ordinary access checks. A procedure **reads configuration back** and compares it with what the design says, and it makes **the calls that a signed-in person or the pipeline's own identity would make anyway**, noting whether each was allowed or refused as the design says. It does not try to get in. The list near the end of this file says what no procedure does.

None has been followed yet. The results table at the end is empty, and a row is added only by a person who followed a procedure (`PC-18` asks the same of the runbooks).

## Rules for every procedure

1. **Go-ahead first.** Start only when the owner has said, in the session, that this environment may be worked in, and only in the resource group named at the keyboard (`10-RULES.md` section 3). The sandbox apps, development and test are the only environments these procedures are written for. Production's checks are the go-live checklist's, and use these procedures' steps at go-live.
2. **Read, then compare.** Configuration is read back from the platform, the pipeline's record or the monitoring workspace. Nothing is changed by a procedure. A change that a result calls for is made by the pipeline, by a release owner through the Studio, or by an administrator, and is then checked again here.
3. **People sign in as themselves.** A build session never signs in as a person (`05-PLAN.md`, lane 6C). Where a step needs a role, the person who holds it takes the step.
4. **Values stay out of the record.** Write the name of a check, a status code, a refusal code, a count, a setting's name and whether it holds. Never write an address, an identifier, a token, a secret or request content. Say where the evidence is kept instead.
5. **Compare by the design, not by a copy.** Each step names the section of the design it compares with. Where a step says "the list the pipeline recorded", the list is in the pipeline's record and nowhere in this repository.
6. **A second reader.** A second person reads the first person's result before it is recorded.
7. **Anything unexpected is a stop.** Each procedure says what stops it. When one is hit, write down what was seen, by name and not by value, tell the delivery lead and the owner, and wait. Do not retry with a different identity, do not try a variant to see what happens, and do not repair the environment from here.

## What these procedures do not do

These are the limits of the lane's brief and of the owner's rules. They hold for every procedure, and a procedure that seems to need one of them is a stop.

- No forged or altered tokens. A token is only ever the one a sign-in gives its holder.
- No scanning or probing of addresses. A procedure calls the addresses it names, from where it says, and no others. A restriction is shown by reading it, not by trying addresses outside it.
- No load or fuzzing. One call, or a few, as a person would make them.
- No attempt to bypass a control. Where a control must refuse, the procedure makes the ordinary call that it must refuse and reads the answer. It does not try another way round.
- No reading of secret values. Secrets are listed by name. If a tool prints a value, stop.
- No use of another person's sign-in. A person who holds no role is a person who really holds none.
- No exploit, no reproduction of a vulnerability, and no test of a live source, a live model or any corporate endpoint (`10-RULES.md` section 1, rule 8).

## Procedures

### P-01 The front door is the only way in

Proves ST-23 (`PC-15`, `PC-19`; the go-live checklist, item 19).

**Purpose.** `studio` is reached only by the front door that the environment's design names, from the ranges it names, and an anonymous call is refused. `broker` and the mock source have no way in from outside.

**Who.** The operator named for the environment, and a second reader. At go-live, for the production gateway, the delivery lead's named operator.

**Before.** The environment is deployed and its smoke check has passed. The corporate ranges and the pipeline's address were given at deployment and are in the pipeline's environment settings. The go-ahead is in the session.

**Steps.**
1. Read back `studio`'s ingress: it is on; it is restricted; the restriction holds the same number of ranges as the pipeline's record says were supplied; it answers over TLS only, at the minimum TLS version the template sets (`07-INFRASTRUCTURE.md` sections 3 and 8.2).
2. Read back that `broker` and the mock source have no ingress from outside their environment, and that, in test, the broker's environment takes calls from the studio subnet only, by the subnet's rules (`07-INFRASTRUCTURE.md` section 4.1).
3. From a corporate address, call the health address with no sign-in. Expect "up" and an empty body.
4. From the same place, call one API address with no sign-in. Expect a refusal as unauthenticated, with the one code the application uses and no detail.
5. Read the headers of that refusal and of one interface file: strict transport security, and a content security policy, on both (`SE-14`).
6. In production only: read back that the health address is not published through the gateway, that the gateway adds a request ID, and that it logs no body and no `Authorization` header (`07-INFRASTRUCTURE.md` section 8.1). Then repeat steps 3 to 5 through the gateway.

**Expected.** The ingress is restricted to the supplied ranges; the other two services have none from outside; the anonymous health call says only that the service is up; the anonymous API call is refused; both headers are present on every response read.

**Refused.** A call from an address outside the ranges is refused by the platform. This procedure does not make one. It shows the restriction by reading it in step 1, and a person who wants it shown by a call makes the call from an address that is outside the ranges in the ordinary course of their work, not for this purpose.

**Record.** One row in the results table: the environment, `P-01`, the date, who took it, who read it, the result, and where the read-backs are kept, with every address removed.

**Stop.** An ingress with no restriction, an empty one, or one wider than the pipeline's record. Any ingress on `broker` or the mock source from outside. An anonymous API call answered with anything but a refusal. A missing header.

### P-02 The network path to the model

Proves ST-22 (`PC-15`, `PC-19`).

**Purpose.** Only `broker` has a route and an identity to the model gateway. `studio` has neither.

**Who.** The operator, a second reader, and the person on the customer's network team whom the owner names, for reading the subnet rules.

**Before.** `broker` is deployed. The rule list that lane 8A gave the platform team is to hand, and so is the model gateway owner's written statement about what it keeps of a prompt and an answer, if the gateway is to be used (`DA-13`). In development the model is the scripted one unless the owner has agreed a session with a real one (`AR-10`).

**Steps.**
1. List `studio`'s setting names. None names a model address, a model adapter or a credential for a source or a model (`06-SPECS.md` section 1).
2. List the role assignments of `studio`'s identity and of `broker`'s, by role name. The route to the model is held by `broker`'s only (`07-INFRASTRUCTURE.md` section 5).
3. Read the outbound rules of the studio subnet and of the broker subnet. Test and production: the studio subnet allows the database, the broker, the key vault, monitoring and sign-in, and nothing else; the broker subnet allows the model gateway and the integration layer at the addresses their owners gave. Development, where one subnet holds both: record that the network cannot tell the services apart and that `studio` is kept from sources and models by holding no credential (`IN-04`).
4. Read `broker`'s own log for the last synthetic run through a model step: the call carries `broker`'s identity, the model asked for, the model that answered and the prompt's digest. With the scripted adapter, read that no call left the environment.
5. Record whether the gateway owner's statement is on file.

**Expected.** Steps 1 and 2 show nothing of a model on `studio`'s side. Step 3 matches the design for the environment's shape. Step 4 matches the receipt shape.

**Refused.** `studio` has no route to the model, shown by steps 1 to 3. The procedure does not ask `studio` to reach the model to see what happens.

**Record.** As P-01, with the statement's presence or absence. An absent statement is an external prerequisite for any real model, and is written as one.

**Stop.** Any model address, adapter or credential among `studio`'s settings. A model route on `studio`'s identity. An outbound rule from the studio subnet to the model gateway. A log line from `broker` that shows request content.

### P-03 Database grants

Proves ST-25 (`PC-15`, `PC-19`).

**Purpose.** `studio` signs in to the database by its identity alone, as the application role, which can read and write rows and cannot change a table. Only the migration job's role owns the schema.

**Who.** The database's Entra administrator, through just-in-time elevation (`ID-10`), and a second reader. No one runs anything against the database from a shell (`AR-28`).

**Before.** The access pass of `07-INFRASTRUCTURE.md` section 6 has run: the roles script has run once and printed what it granted. That output was saved by the administrator who ran it.

**Steps.**
1. Read back the server's sign-in settings: Entra sign-in only, password sign-in off (`IN-05`).
2. Read the list of identities the server knows as roles: the application role for `studio`'s identity and the migration role for `migrate`'s, and no other.
3. Read the saved output of the roles script. It states the application role's rights on the product's tables as read and write, with no right to create, alter or drop, and the migration role as the owner.
4. Read the migration job's record for the latest deployment: it ran before the new revision and succeeded, and it is the only thing that changed the schema (`07-INFRASTRUCTURE.md` section 10).
5. Read the server's backup setting: point-in-time backups kept for 14 days.

**Expected.** Entra only; two roles for two identities; the application role without a right to change a table; the schema changed by the job alone.

**Refused.** The application role must not be able to change a table. This procedure shows that by the privileges as granted in step 3, which is the reading of "shown unable to change a table" in `PC-19` that does less and is true. It does not attempt a change. If the owner wants the refusal shown by an attempt, that is the owner's decision, written down, and the attempt is made by a job with its own identity, not from a shell. A read of effective privileges from the database's own catalogue would be stronger than the script's output. It needs a place to run that touches no record and is not a person's shell (`AR-28`), which lane 8A or 8B would have to give. Until then step 3 rests on the script's own output, and the record says so.

**Record.** As P-01.

**Stop.** Password sign-in on. A role that is neither of the two. An application role with a right to change a table. A schema change in the record that the job did not make. A roles script whose saved output is missing.

### P-04 Identities and secrets

Proves ST-26 (`PC-15`).

**Purpose.** Each workload has its own identity, none is shared, each holds only what `07-INFRASTRUCTURE.md` section 5 says, and the key vault holds the key ring and at most one source secret. No sign-in secret is stored anywhere.

**Who.** The operator and a second reader, with the delivery lead's access-review owner for the list of who administers the vault.

**Before.** The three passes of `07-INFRASTRUCTURE.md` section 6 are done for the environment.

**Steps.**
1. List the managed identities in the environment's resource group. There is one for each of `studio`, `broker`, `migrate`, `rotate-key` and, where it exists, the mock source. No two workloads use one identity.
2. For each identity, list its role assignments by role name and by the kind of scope. Compare with the table in `07-INFRASTRUCTURE.md` section 5.
3. List the secrets in the key vault by name. The key ring, and in production at most one source secret. Read no value.
4. Read the vault's settings: role-based access, soft delete, purge protection and, in test and production, public access off.
5. Read the registry's settings: admin user off, anonymous pull off, and in test and production only the pipeline identity may push.
6. List each application's setting names. None holds a secret by value: a secret is a reference to the vault or absent.
7. Ask the project's administrators to read out that the pipeline's service connection for the environment is federated and holds no stored secret, and that its identity is limited to that environment's resource group and the subnets it joins (`IN-11`).

**Expected.** One identity for each workload; roles as designed; secrets as designed; settings as designed.

**Refused.** No person, and no workload but the one that needs it, can read the key ring. This procedure shows it by the role assignments in step 2. It does not read the ring.

**Record.** As P-01.

**Stop.** A shared identity. A role assignment beyond the table. A secret in the vault that is not the key ring or the one source secret. A tool that prints a secret's value. A setting that holds a secret by value.

### P-05 Environments are kept apart

Proves ST-34 (`PC-13`, `PC-15`, `PC-20`).

**Purpose.** What is shared below production is the recorded list and nothing else, and production shares nothing with another environment (`SE-09`).

**Who.** The operator, a second reader, and the identity team's owner of the registrations.

**Before.** At least two of the environments exist. The recorded list is in the threat model, rows TM-12, TM-15 and TM-16.

**Steps.**
1. For each environment, read which sign-in registration its audience and its tenant settings name. Write only "same as" or "different from" for each pair. Expected: the sandbox apps and development, same; test, different; production, different.
2. Read each database's and each key vault's role assignments. No identity of another environment appears in them.
3. Read the rules of the development and test subnets. Neither allows anything from the other.
4. Read where each environment's private endpoints sit. Write whether development's and test's share one subnet, and if they do, whether rules for private endpoints are switched on there (`07-INFRASTRUCTURE.md` section 4.1).
5. Read the production parameter file's declarations as the template test shows them in the gate: no mock source, no source declared synthetic, no provisional certification record allowed (`PC-15`). Cite the run.
6. Read that the mock source's image is its own and is not in any production registry.

**Expected.** The shared things are exactly the ones in the list, and each is accompanied by its control: sign-in for the registration and the endpoint subnet, the token check for the outbound address.

**Refused.** Test refuses tokens issued for development's registration. That is shown by step 1, by the different settings, and by the automated token checks in the gate (`PC-08`). It is not shown by presenting a development token to test.

**Record.** As P-01, with the list of shared things as found.

**Stop.** A thing shared that is not in the list. A production resource that appears in another environment's list. A mock or a synthetic source in production.

### P-06 A signed release is the only thing that reaches an environment

Proves ST-28 (`PC-16`).

**Purpose.** An environment runs only the images that the pipeline signed, by digest, and the platform's own record agrees.

**Who.** The operator and a second reader. The person who administers the pipeline's signing vault is told, and does not take part.

**Before.** Lane 8B's pipeline has deployed to the environment at least once.

**Steps.**
1. Read the pipeline's record for the latest deployment: the signature check ran before the new revision started. For test and production, it ran again after the copy.
2. Read the digests that the environment's applications and jobs run, and compare them with the digests in that record. Write "equal" or "different".
3. Read who holds the right to push to the environment's registry and to change a revision. Test and production: the pipeline's identity alone. The sandbox and development: everyone with the contributor role on the group. Write which, and count the people in the second case.
4. Read that the alert for an image or revision changed by anything but the pipeline exists, is switched on, and goes to the group named for the environment (`OP-02`).
5. Read the list of whoever can administer the signing vault, as lane 8B recorded it, and compare it with the last access review. Whoever can administer the vault could sign (`07-INFRASTRUCTURE.md` section 10).
6. Read that the public half of the signing key in the repository is the one the pipeline's check uses.
7. Read the pipeline's test of the refusal: the record of the run in which the check refused an image that was not signed, made in a throwaway registry by lane 8B's own test.

**Expected.** Every running digest is a signed one from the pipeline's record; the pushing rights are as designed; the alert is on; the vault's administrators are the recorded few.

**Refused.** An unsigned or altered image is refused before a revision starts. This procedure reads the record of that refusal in step 7. It does not make an unsigned image or ask the pipeline to deploy one.

**Record.** As P-01.

**Stop.** A running digest that is not in the pipeline's record. A person with the right to push in test or production. An alert that is off or has no one to tell. A vault administrator not on the list.

### P-07 After a restore, and the audit alerts

Proves ST-12 and ST-13 (`PC-11`; `OP-03`).

**Purpose.** In the restore rehearsal in test, show that after a restore `studio` refuses activations and decisions until a release owner reconciles; that the reconciliation lists every lost change and applies each lost restriction again; and that the alerts on the audit chain and on the anchors exist and act as designed.

**Who.** The operator who follows the restore runbook, a release owner who is a person, and a second reader. Lane 9D has added declines and retirements to the reconciliation: where it has not merged, they are not in the lists this procedure expects.

**Before.** Test holds synthetic data that includes at least one suspension, one block, one removed calling application, one scope grant and one activation made after the backup point. The restore runbook is open. The alert rules of `07-INFRASTRUCTURE.md` section 9 are deployed.

**Steps.**
1. Before the restore, read that the alert rules for the audit chain and for the anchor stream exist, are switched on, and go to the build team (`OP-02`). Record the last anchor's number.
2. Follow the restore runbook as far as `studio`'s start against the restored database.
3. At start, read that `studio` reports its chain behind the last anchor and that the audit-chain alert fired.
4. As the release owner, try one activation and one decision, as an ordinary action. Expect each to be refused with the restore's own code.
5. As the release owner, start the reconciliation in the Studio. Read its output: every authority change made after the backup point is listed; each lost restriction is applied again and the audit record names the reconciliation; each lost grant is listed for a person to do again; lost decisions and results are listed by request.
6. Read the anchor-stream alert's state after the reconciliation. The restore reuses audit numbers, so record whether it fired and why, as seen, without causing anything further.
7. Run the full verification of the chain as a person who holds the audit right. Expect no break after the reconciliation.
8. Read that no person's role came back by the restore: roles come from sign-in on every request (`ID-13`).

**Expected.** As the design says in `06-SPECS.md` section 5 items 6 and 9. What the design says it cannot detect (`06-SPECS.md` section 5 item 10) is not shown here.

**Refused.** Activations and decisions until the reconciliation has run (step 4).

**Record.** As P-01, and the restore runbook's own record. Keep the reconciliation's output, with names and counts only, with the rehearsal's evidence (`OP-03`).

**Stop.** An activation or a decision accepted before the reconciliation. A lost restriction not applied again. A chain that does not verify after the reconciliation. An alert that did not fire where the design says one does.

### P-08 Expected and refused access, by role

Proves ST-04, ST-05 and ST-11 in a deployed environment, and NEW-02 (`PC-08`, `PC-19`).

**Purpose.** With real sign-in, each role gets what the design gives it and is refused what it does not get. This is the ordinary acceptance of access, made by the people who hold the roles.

**Who.** One person for each role under test, signed in as themselves, a note-taker and a second reader. The delivery lead names them. In test, the acceptance script's people are these people.

**Before.** The registration has the roles assigned to the named people from the owner's list, and nobody holds a releasing role together with a building role (`DM-05`). The environment has synthetic data only.

**Steps.** Each row is one ordinary call, made by the person named, and the answer read.

| # | Who | Call | Expected |
|---|---|---|---|
| 1 | No one signed in | Any API address | Refused as unauthenticated, with the one code |
| 2 | The pipeline's own identity (the smoke application) | Its smoke call, with its own token | Refused with the code for an unregistered application. This is the smoke check |
| 3 | A person who holds no role | Open the Studio and make any API call | The page opens, nothing else: each API call is refused for want of a role |
| 4 | Analyst | Create a draft, run its cases, submit it | Allowed |
| 5 | Analyst | Activate that version | Refused: no right |
| 6 | Release owner | Submit a version | Refused: no right |
| 7 | Release owner | Activate a version that another person submitted | Allowed |
| 8 | Requester | Submit a request | Allowed |
| 9 | Requester | Decide a review | Refused |
| 10 | Reviewer | Decide a review of a request another person raised | Allowed |
| 11 | Reviewer | Submit a request | Refused |
| 12 | Any role | Read a request outside their scope | Not shown, and the same answer as for a request that does not exist (`ID-18`) |
| 13 | Release owner | Block a synthetic person (development and test only), then that person makes any call | The next call is refused at once. Then unblock |
| 14 | The identity team's read-out | Whether anyone holds both a building and a releasing role | No one does |

**Expected.** As the table.

**Refused.** The refusals in the table, each read as an answer to the call. No refusal is looked for by changing the call.

**Record.** As P-01, with the table's row numbers and the codes seen. Rows 4 to 12 may be taken as the stages of the acceptance script and need not be run twice.

**Stop.** A role that does something its row says it must not. A refusal with a different code or with detail in it. A block that does not stop the next call.

That a person who edited, submitted or confirmed a version cannot activate it is held by the gate's tests (row ST-04), because showing it live would need one person to hold roles from both sides, and in development and test nobody does. Row 14 is the live check that nobody does.

The refusal of a token meant for another audience, of an ID token, of a token with a wrong issuer, audience, signature or expiry, and of any token on the broker but `studio`'s, is held by the automated checks of `PC-08` and `PC-10` in the gate, with synthetic keys. It is not repeated here, because showing it live would mean presenting tokens of the wrong kind to a deployed environment.

### P-09 Telemetry carries no request content

Proves ST-14 in a deployed environment (`PC-09`).

**Purpose.** A marker placed in a synthetic request does not appear in any log, trace or metric that the environment exports.

**Who.** A person who holds the requester role and one who holds the reviewer role, the operator who can query the monitoring workspace, and a second reader. Development, with synthetic data only.

**Before.** Lane 7F has merged and its marker test passes in the gate. Telemetry is on. The marker is a short phrase made for this check, with no meaning, which the operator writes on the day and keeps off every other record.

**Steps.**
1. The requester submits one synthetic request whose note holds the marker. The reviewer decides it. Both do what they would do anyway.
2. Wait for the export interval, then query the workspace's tables for the marker over the period of the run.
3. Query the same tables for the run's request ID, to show that the telemetry of the run is there to be searched.
4. Write the counts: marker, none expected; request ID, one or more.

**Expected.** No row holds the marker, and the run's telemetry is present.

**Refused.** Request content in telemetry (`SE-08`).

**Record.** As P-01, with the two counts and not the marker.

**Stop.** Any hit. Do not copy it. Write the name of the table and the count, tell the delivery lead and the owner, and follow the incident runbook's steps for content in a log.

## Results

A row is added when a person has followed a procedure and a second person has read the result.

| Environment | Procedure | Date | Followed by | Read by | Result | Where the evidence is kept |
|---|---|---|---|---|---|---|
| - | - | - | - | - | none taken yet | - |

## What these procedures wait for

| Procedure | Waits for |
|---|---|
| P-01 | An environment deployed by the pipeline (lanes 8A, 8B, 8E); for the gateway, the production landing zone and the customer's firewall team |
| P-02 | `broker` (lane 7D); the template and its subnet rules (lane 8A); the model gateway owner's statement, which is the AI platform team's (`09-GATES.md`) |
| P-03 | The roles script (lane 8A) and the access pass, which an administrator and the database's Entra administrator run (`07-INFRASTRUCTURE.md` section 6); a place to read effective privileges that touches no record |
| P-04 | The three passes; the project administrators for the service connection |
| P-05 | Test, which needs the platform team's subnets and the identity team's separate registration (`ID-12`) |
| P-06 | The pipeline (lane 8B) and the customer's Azure DevOps project |
| P-07 | Lane 7E, the restore runbook, and test; lane 9D for declines and retirements |
| P-08 | Lane 7C and named people with roles assigned by the identity team |
| P-09 | Lane 7F, and development with its monitoring workspace |
