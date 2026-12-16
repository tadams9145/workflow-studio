# What the program needs from the customer's platform team

Confirm the proposed network, DNS ownership, role assignments, service connections and environment lifecycle with the platform team. Record any differences before using the templates.

Every value is a placeholder in double angle brackets, such as `<<test-studio-subnet>>`. The platform team's answer supplies the real names. The program's pipeline takes them as environment settings at deployment, and nothing here or in any template holds one. Send this list as an attached file, not pasted into a message (ID-12). Where a request needs an address, send it on its own, using the approved private channel.

**What the program does and does not do.** The program creates no network below production, and changes nothing of the network. It places its own container environments and private endpoints on the subnets named here, in its own resource group. It never edits a subnet, a security group, a route or a name zone.

**Meanwhile.** Development runs in the sandbox's shape until its subnet exists (IN-02). Nothing in the build waits on any row below. Proofs wait, and the "Waits" column of each table says which.

## 1. Before anything else: homes and dates

| # | Ask | Why | Waits |
|---|---|---|---|
| 1.1 | Extend the removal date of both resource groups the program can use, or name a new home | Both carry a removal date in February 2027, which falls inside the build. The customer's non-production network sits in one of them. A move is a fresh deployment, because everything is created from templates | Mid-January |
| 1.2 | A resource group for development, and a resource group for test, each with its name | Development is meant for the empty Commercial Finance group unless you name another. Test must be a group the build team cannot reach (ID-11) | Wave 8 |
| 1.3 | A resource group for the pipeline's own resources, apart from every environment | It holds the key vault with the image-signing key and nothing else. Development's group serves until you name one | Before the first deployment to production |
| 1.4 | Headroom in the region's limit on container environments | The limit was fifty across the subscription and forty-one were in use on 8 December. Release 1 adds one in development and two in test, and two more in production | Wave 8 |
| 1.5 | Whether a container environment joined to the non-production network may have a public address limited to the corporate ranges | It is how staff reach `studio` below production (IN-02). If policy refuses, we ask for a private path from the corporate network, and the owner decides what shape test takes | Wave 8 |
| 1.6 | Whether the program's resources must be in Terraform, as the network is | The program writes Bicep for what it owns (IN-10) | Wave 8 |
| 1.7 | Accept Container Apps: two container environments in test and production, one in development | IN-04 | Wave 8 |

Meanwhile: development runs in the sandbox's shape, and the templates are written to take either answer.

## 2. Subnets to add to the non-production network

Three subnets, each with its own security group. The sizes follow the vendor's minimum for a container environment with workload profiles, with room to double; the lane's figures below are a starting point for you to correct, taken from the vendor's documentation as the planning session knew it.

| Subnet | Placeholder name | Holds | Proposed size | Delegation | Attach to the outbound gateway |
|---|---|---|---|---|---|
| Development studio environment subnet | `<<development-studio-subnet>>` | `studio`, `migrate`, `rotate-key`, and in development also `broker` and `mock-source` | /26 | `Microsoft.App/environments` | Yes |
| Test studio environment subnet | `<<test-studio-subnet>>` | `studio`, `migrate`, `rotate-key` | /26 | `Microsoft.App/environments` | Yes |
| Test broker environment subnet | `<<test-broker-subnet>>` | `broker`, `mock-source` | /26 | `Microsoft.App/environments` | Yes |

- Each subnet is delegated to the container platform and attached to the network's outbound gateway, because test and development leave the network by it and the pipeline's agents call `studio` at its public address from the gateway's one address. That address is asked for in section 6.
- A container environment cannot join a network after it is created. Development is created again when its subnet arrives, so its subnet is the one with the longest wait.
- Room to double: each size above is twice the vendor's smallest figure. Say if your standards need more.

Meanwhile: development runs in the sandbox's shape, in one container environment joined to no network, and test waits for its two subnets or for the owner's decision on its shape (IN-02).

## 3. Security-group rules for each subnet

The program cannot edit these. Where a destination cannot be written as a service tag or an address range, the rule is the nearest tag, and the threat model records the gap (there is no firewall below production). Rules the container platform itself requires come on top of these; you know them better than we do.

| Subnet | Inbound | Outbound |
|---|---|---|
| `<<development-studio-subnet>>` | To `studio` only, at the environment's public address, from `<<corporate-ranges>>` and from `<<pipeline-agent-outbound-address>>`. Nothing from `<<test-studio-subnet>>` or `<<test-broker-subnet>>` (SE-09) | To the private-endpoint subnet; Entra sign-in and monitoring by service tag; and what development's `broker` calls, which is nothing live while development holds synthetic data only |
| `<<test-studio-subnet>>` | The same ranges and the same one address. Nothing from the development subnet | To the private-endpoint subnet; to `<<test-broker-subnet>>`; Entra sign-in and monitoring. Nothing else |
| `<<test-broker-subnet>>` | From `<<test-studio-subnet>>` only | To the private-endpoint subnet; Entra sign-in and monitoring; the model gateway and the integration layer, at the addresses their owners give, which are asked for in their own rows of `09-GATES.md` |

Two gaps the threat model will record, so please tell us if either is wrong:

- Everything in the network leaves by one address, and each `studio`'s ingress allows that address so that the pipeline can reach it. Development can therefore reach test's front door. Test accepts tokens for its own registration only, and that is what stops it.
- Where both environments' private endpoints share one subnet, the rules on that subnet govern private endpoints only if private endpoint network policies are switched on for it. Section 4 asks you to choose.

## 4. Private endpoints: Option A or Option B

The program creates the private endpoints on the subnet you give it. The choice of subnet is yours, and either works.

- **Option A.** Switch on private endpoint network policies on the existing private-endpoint subnet, with rules that let each environment's subnets reach its own endpoints only. The setting then governs the Finance AI pilot's endpoints on that subnet as well.
- **Option B.** Add a private-endpoint subnet for each environment, `<<development-endpoint-subnet>>` and `<<test-endpoint-subnet>>`, each at /27 with room to double, with the same setting on and the same kind of rule. Nothing the Finance AI pilot owns is affected.

If you choose neither, each database and key vault is kept to its own environment by Entra sign-in and role-based access alone, and the threat model says so (SE-09).

Each environment's endpoints are for its database and its key vault, and for test's registry. The build agents' subnet may reach all of them.

## 5. Private name zones, and the names inside them

| Zone | Exists? | Used for |
|---|---|---|
| The database service's private zone | Yes, per the inventory | Each environment's database endpoint |
| The registry's private zone | Yes, per the inventory | Test's registry endpoint |
| The key vault service's private zone | **No: please add** | Each environment's key vault endpoint |
| One zone for the domain of each internal container environment | **No: please add** for test's `studio` environment and its `broker` environment | `studio` calls `broker` by the broker environment's internal name over HTTPS (`07-INFRASTRUCTURE.md` section 4.1) |

- The program creates each private endpoint in the first pass and cannot write its name into your zone. After the first pass, please write each endpoint's name into its zone, through the endpoint's zone group. The program's request for that comes as an attached file as soon as the first pass has produced the names (`07-INFRASTRUCTURE.md` section 6).
- The alternative is to give the identity that runs the first pass the right to join the zone, so that each endpoint registers its own name. Say which you prefer.

Meanwhile: until the zones exist, an environment's database and key vault stay reachable only in the sandbox's shape that development takes, behind Entra sign-in, with synthetic data only.

## 6. The pipeline's agents

| Ask | Why |
|---|---|
| The one outbound address that the pipeline agents' calls to `studio` arrive from, `<<pipeline-agent-outbound-address>>`, and confirmation that the new subnets are attached to the same gateway, so that it is the same address | The allowlist on each `studio`'s ingress holds corporate ranges and this one address, and nothing else (`07-INFRASTRUCTURE.md` section 4.1) |
| That the build agents' subnet reaches the registry, Azure management, the package feed and each environment's `studio` | The jobs need all four (IN-12) |
| Whether the agent image carries Python at the version the repository pins, uv, Node 24 and a browser, or you will add them | Lane 6B's gate runs on your agents. Otherwise the gate runs in a container job from an image the pipeline builds, from base images and package sources you allow (`07-INFRASTRUCTURE.md` section 7) |
| Whether the pool's agents may run a container build, and which of the two tools for signing and scanning images you allow on them | Lane 8B signs and scans images on the agent. Without a container tool the pipeline cannot build an image |

## 7. Azure DevOps, service connections and who may assign roles

| Ask | Why | Waits |
|---|---|---|
| A project in your Azure DevOps with a repository, a package feed and use of the managed agent pool | The pipeline, the code's private home and the private package feed (IN-11, IN-12, SE-12, SD-10) | Before wave 8; the feed in wave 9 |
| Service connections of the program's own, one for each environment, each with its own identity limited to that environment's resource group and the subnets it joins | In place of the one the Finance AI pilot shares (IN-11) | Wave 8 |
| For test and production: make the pipeline's identity, its service connection, its role on the resource group, and its right to join the environment's subnets, **before the first pass** | Nobody in the program has access there (ID-11; `07-INFRASTRUCTURE.md` section 6). For development the program makes the identity and an administrator grants the roles in the second pass, unless you prefer to make it | Wave 8 |
| An approval check on the pipeline's environments `test` and `production`, with the delivery lead's group as approver | The named approvals are approval checks, so who approved and when is in the pipeline's record (`07-INFRASTRUCTURE.md` section 10) | Wave 8 |
| Who runs the second pass: the role assignments template, and the two database roles from the script in the repository | Neither the build team nor the pipeline may grant access. A pipeline identity you allow to assign roles within the resource group is enough (IN-15) | Wave 8 |
| Just-in-time elevation for operators, and a break-glass account | ID-10 | Wave 8 |
| Where a database restore is run, and by whom | An operator with just-in-time elevation follows the runbook (`06-SPECS.md` section 17) | Wave 8 |
| Whether a queue service is a required standard | None is used (AR-05). Adding one is new design work | Wave 8 |
| Database and registry sizes | The templates take the defaults of IN-05 and IN-07: burstable in development, general purpose in test and production; Basic registry in development, Premium in test and production | Wave 8 |

Meanwhile: the gate is run by hand on Linux, and pushes go only to the private GitHub repository on the owner's word (WK-09). The package feed's stand-in is the pipeline's run files (SD-10).

## 8. Production: the target, until a landing zone is named

Everything in this section waits for the customer to name a production landing zone (IN-01 to IN-03). The templates for it exist and create nothing.

| Ask | Why |
|---|---|
| A subscription for production, and a spoke network with four subnets, peered to your hub, each with its own security group, and a default route to the hub firewall | The target in `07-INFRASTRUCTURE.md` section 4.2: the studio environment, the broker environment, private endpoints, and API Management |
| Firewall rules by name, not by address, for each subnet. Lane 8A supplies the list of names | From the studio subnet nothing but Entra sign-in and monitoring is allowed out. From the broker subnet: Entra sign-in, monitoring, the model route `<<model-gateway-name>>` and the integration layer `<<integration-layer-name>>` |
| Confirm the front door: your web application firewall, then API Management on a tier with a service-level agreement that runs wholly inside a virtual network | IN-03. If you prefer the firewall to forward to `studio` directly, nothing in the application changes |
| An agent with a path to the production network | Production deployments run from it (IN-12) |

## 9. What the program asks you to write down, and what it hands back

The program hands the platform team: this list; the names of its private endpoints after the first pass; and, for production, the list of names each firewall rule needs.

The platform team hands back: the placeholders above filled in, as an attached file; confirmation of each choice (Option A or B, the zones' route, the removal dates); and the dates by which each row will exist. Keep the response in the approved private change record.

Escalate incompatible requirements to the platform owner before deployment.
