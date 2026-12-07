# What is simulated in the pricing and supplier onboarding reviews

| What the audience sees | What supplies it |
| --- | --- |
| Pricing requests, agreements, change lines, amounts and cited documents | Synthetic fixtures. Each new request gets a new identifier and source timestamp. The price thresholds and approval level are fictional demo policy. |
| Supplier records, regions, risk tiers and document status | Five fictional records in a synthetic registry operation. The requester chooses one and types an annual spend. No supplier system is read. |
| The supplier review route | A versioned rule shipped with the type. Its spend threshold, risk tiers and regions are fictional demo policy. The rule recommends a route. The reviewer decides. |
| AI draft | A scripted adapter. For pricing it returns deterministic text from the synthetic request and agreement identifiers. For supplier onboarding it returns one fixed sentence. No model provider receives a request. The rules calculate the route. The reviewer decides. The draft is shown to the reviewer as a labelled draft and is left out of the saved result. |
| SAP source and downstream status | Cited text and local fixture records stand in for source systems. Approval saves an assessment in the Studio. It sends nothing to SAP, a supplier system, a purchasing system or another system of record. |
| Local identities | Short-lived fixture access codes select six role identities on loopback: developer, rule owner, analyst, release owner, requester and reviewer. The release author and activator are distinct, as are the requester and reviewer, and a rule's author and its approver. The SDK rehearsal supplies a test reviewer. |
| Approved operations and rules | When a demo workspace is seeded, one fixture identity registers each type's synthetic operations and rule, and the release owner identity approves them. No person read them at that moment. A rule version published afterwards waits for a second person. |
| The time by which a request must be decided | Computed by the Studio from the review's expiry and the age of its evidence. The limits are demo settings. How long a request may wait has not been agreed with Ecolab. |
| Suspending and restoring a version | Real in the local Studio: a suspended version refuses new requests and decisions until it is restored and activated again. Retiring versions, and what callers of an old version should see, are not designed. |
| Hosted sandbox design | One Container Apps replica with an in-process worker and local SQLite. The app reseeds synthetic parts at startup. Replacing or restarting the container resets demo state. Hosted verification is recorded separately in the build report. The sixth role, rule owner, must be added to the sign-in registration before any hosted use. |

Each SDK quickstart runs Studio in-process on the local machine. The exported worker calls the local Studio on loopback. The worker reads the result that the Studio approved and records it once in a local SQLite file. The supplier example's consumer does the same with a local SQLite inbox. Neither writes a supplier record, a purchase order or a price.

The two recorded rehearsals drive every role in scripted sessions operated by the build team. In the rehearsal for a certified type, some refusals are shown through the API because the screens give no way to try them: wiring AI text to the saved result, removing the review, pinning an unapproved rule version, and an analyst's attempts to save a workflow of no type or to activate. Each step's saved file says where that was done. Ease of use by an unaided customer has not been measured.

Everything a typed screen holds is in the page's memory. A browser reload forgets it. The other known limits of the typed screens are listed in the build report.

The Studio records decisions in its own store. An external trust service, a real model and live source integrations are outside this demo. The local tests and rehearsals do not constitute a customer security review or approval.
