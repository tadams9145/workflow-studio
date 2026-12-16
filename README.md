# Workflow Studio

Build a review workflow, rehearse it on synthetic cases and submit it for independent activation. Reviewers decide from a versioned evidence packet. Applications can retrieve approved results using the original request key. The local demo covers pricing review and supplier onboarding without a cloud account.

| Your goal | Start here |
|---|---|
| Make a change | [Contributor guide](CONTRIBUTING.md) and [architecture](docs/ARCHITECTURE.md) |
| Work as a coding agent | [Shared instructions](AGENTS.md) |
| Integrate a development environment | [Azure setup](docs/AZURE-SETUP.md), [configuration](docs/CONFIGURATION.md) and [security](docs/SECURITY.md) |
| Present or evaluate Studio | [Demo script](docs/DEMO.md) and [analyst and SDK guides](docs/guides/README.md) |
| Add a workflow type | [Type kit](docs/type-kit/README.md) |
| Verify a change | [Testing matrix](docs/TESTING.md) |

## Get the VM handoff

Use Linux x86-64 or WSL2 with the checkout in its Linux filesystem. Obtain the approved private repository URL and expected commit separately. Set `REPO_URL` in your shell without embedding credentials. For a new handoff clone run the following.

```bash
git clone --single-branch --no-tags --depth 1 --branch integration/azure-vm "$REPO_URL" studio
cd studio
git rev-parse HEAD
git status --short
```

Compare the commit with the supplied value and require a clean initial checkout. Resolve any mismatch before integrating. Existing contributors should use the assigned branch and preserve their current work. Release qualification requires more history than this shallow clone provides.

## Build locally

Use Git, GNU Make, Bash, CPython 3.12.13, uv 0.11.16 and Node.js 24 with npm. Use approved package sources. The commands also support a local rehearsal on Apple silicon. Start in the repository root with a clean development environment.

```bash
make doctor
make setup
make build
make test-integration
```

Setup installs locked dependencies and requires package access or a populated cache. A restricted VM may require an approved mirror or a separately supplied offline kit. A Git clone has no kit bundle. The build creates the UI, API reference and guides. Check the [expected results](docs/TESTING.md) before integrating.

## Run Studio

Use `make dev` for a disposable workspace at http://127.0.0.1:8787 or `make demo` for the [seeded walkthrough](docs/DEMO.md) on port 8788. Both run in the foreground. Keep printed fixture codes private. Stop with Ctrl-C. The workspace ends with the process.

Use `make help` for the command list. The local checks and demo need no cloud permissions. Keep private settings outside Git. This checkout confers no authority to publish, provision or deploy.

See [third-party notices](THIRD_PARTY.md) for licensing.
