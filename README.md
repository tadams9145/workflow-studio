# Workflow Studio

Build a review workflow, rehearse it on synthetic cases and submit it for independent activation. Reviewers decide from a versioned evidence packet. Applications can retrieve the approved result by request key.

## Start on the VM

Use Linux x86-64 or WSL2 in its Linux filesystem. Obtain the private repository URL and expected commit from the handoff owner. Use your approved Git client and package sources. Keep tenant configuration outside this checkout.

```bash
git clone --single-branch --no-tags --depth 1 --branch integration/azure-vm "$REPO_URL" studio
cd studio
git rev-parse HEAD
git status --short
```

Compare the printed commit to the supplied value and require a clean tree. Stop on any mismatch. For an existing clone start in the repository root. Use CPython 3.12.13, uv 0.11.16 and Node.js 24 with npm. Use a native Chromium browser for the keyboard check.

```bash
uv sync --locked --all-packages --extra postgres --group dev
(cd studio-ui && npm ci --ignore-scripts --no-audit --no-fund && npm run build)
STUDIO_STORE_MAC_KEY="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')" \
  .venv/bin/python scripts/build_api_docs.py --output studio-ui/dist/api-docs
.venv/bin/python scripts/build_guides.py --output studio-ui/dist/guides
```

Run the [local checks](docs/TESTING.md) first. Then use the [demo script](docs/DEMO.md) to launch a disposable local Studio. No cloud account is needed for either step. A restricted VM needs an approved package mirror or a separately supplied offline kit. The kit launcher requires its own bundle and cannot bootstrap a Git clone.

## Azure development

Read the [architecture](docs/ARCHITECTURE.md), [Azure setup sequence](docs/AZURE-SETUP.md), [configuration](docs/CONFIGURATION.md) and [access requirements](docs/SECURITY.md). Return the local results and missing platform decisions before making changes in a tenant. This branch carries no deployment authorization.

The [analyst and SDK guides](docs/guides/README.md) ship with Studio. The [type kit](docs/type-kit/README.md) explains how to add a workflow type. See [third-party notices](THIRD_PARTY.md) for licensing.
