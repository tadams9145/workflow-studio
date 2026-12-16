# Workflow Studio VM session

Start at [README](../README.md). Check the approved commit, build the interface and run [local verification](../docs/TESTING.md) before connecting services. Use the [demo](../docs/DEMO.md) for a synthetic walkthrough.

Read the [architecture](../docs/ARCHITECTURE.md), [Azure sequence](../docs/AZURE-SETUP.md), [configuration](../docs/CONFIGURATION.md) and [security requirements](../docs/SECURITY.md). Select the `vm` plan for the managed environment. Compare it with the current owners' requirements. Never assume that an existing resource belongs to this checkout.

Keep tenant values, credentials, private inventory, business data and generated evidence out of Git and chat. Use approved private configuration and synthetic inputs. Do not change roles, provision, deploy, push, trigger a pipeline or connect a live source without authorization for that environment and action.

Report the commit, tool versions, checks passed or pending, missing permissions by role and next steps. Separate local results from tenant observations. Close any temporary listeners you started.
