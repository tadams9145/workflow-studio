# Workflow Studio architecture

An analyst builds a workflow in Builder or a developer authors one through the SDK. The authoring surface owns edits to its draft. A submitted version freezes the definition and case evidence. A separate release owner activates that version. Each accepted request stays bound to its release.

1. The [web client](../studio-ui/src) and [SDK](guides/sdk-guide.md) call the [Studio API](../packages/workflow-studio-server/src/workflow_studio_server/api.py). Server checks determine identity, role and scope.
2. The runtime records the request key and run, then schedules work. Callers recover uncertain outcomes with the same key. A retry must preserve the input.
3. The [broker](../packages/workflow-studio-server/src/workflow_studio_server/broker) reads approved sources and mediates model calls. Development uses synthetic sources and scripted responses. Reviewers see source facts separately from proposed text.
4. A reviewer examines the packet. A stale pricing packet needs another check before a decision. Approval records a result. Return records a reason and leaves the result empty. Consumers must deduplicate effects.

## Runtime boundaries

The local demo uses loopback, fixture identities and SQLite. The [managed deployment](../deploy/platform/applications.bicep) uses an allowlisted Studio HTTPS endpoint, Entra identities, an internal broker, a separate synthetic source and PostgreSQL. The database migration and key-ring jobs have distinct identities. A single active writer owns work. Audit anchors support reconciliation after recovery.

Start with the [pricing result contract](reference/pricing-application-api.md) or [workflow ownership rules](reference/workflow-authoring-ownership.md) for implementation details. Use the [operations runbooks](runbooks/README.md) for recovery and the [Azure setup sequence](AZURE-SETUP.md) for deployment dependencies.
