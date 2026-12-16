# Run the release gate

`scripts/gate.sh` runs local release checks and records the outcome of each step. The automated gate in `azure-pipelines.yml` has not run as part of this handoff. Confirm branch triggers, hosted prerequisites and an approved build agent with the DevOps owner.

## What you need

- Linux, the Python version in `.python-version`, uv 0.11.16, Node 24, Git and gitleaks.
- Chrome or Chromium that is already installed, with its path in `STUDIO_BROWSER_EXECUTABLE`.
- A tree of accepted history, which `--trusted` names. Kept findings may only shrink against it. `scripts/gate_linux.sh` makes this tree for you; a run by hand needs one.
- About an hour. The recorded full runs took between 34 and 53 minutes, most of it in the browser files, the walk-through and the breakage check.

## Run it

From the root of the repository:

```sh
export STUDIO_BROWSER_EXECUTABLE=/path/to/chrome-or-chromium
scripts/gate.sh --trusted /path/to/accepted-history --port 8787 --walk-port 8795
```

Add `--breakage` whenever a screen or a rehearsal changed. Give each run its own ports: the lead uses 8787, a lane uses the one it was given, and both rehearsals and the walk-through take their ports from `--port` and `--walk-port`. `--out` names a new folder under `.demo-tmp/`; without it the script makes one named for the time.

Every part writes its own log in that folder, and `summary.tsv` lists each part with its exit code and seconds. A part that fails prints the end of its log, and the gate carries on with the parts that do not depend on it. It ends with `PASSED` and exit code 0, or with `FAILED:` and the parts that failed, and exit code 1. If a part that others need fails, it says `Stopped:` and names it.

No server the gate starts listens anywhere but `127.0.0.1`. Each is started and stopped by the script that needs it. If a run is interrupted, check that its ports are closed before you start another.

## Where there is no Linux machine

`scripts/gate_linux.sh` runs the same script in a container, from a machine that has a container engine. It builds the toolchain from `scripts/gate_toolchain.Dockerfile`, picks accepted history for you (`--accepted-record`, or the pinned starting commit), decides whether the breakage check is needed (`--breakage-since`), and keeps the container's output in quarantine until it has been cleared of environment values.

### Source evidence for installed applications and upgrades

Use a clean checkout for a direct run. The installed exercises check the build manifest and the source tree before and after each run. On Linux the launcher passes a read-only fingerprint of the checked commit, its tree and its exportable Git blobs. The container compares file names, executable bits, link targets and contents against that fingerprint without receiving the Git database. The package checks run on both regular builds and release candidates.

The Linux build writes its immutable image ID with `--iidfile`. The launcher validates that ID and runs it with pulling disabled. Both `q01.json` and `invoice-workers.json` record it under `inputs.image` with `inputs.image_role` set to `gate_toolchain`. A native run leaves both fields null. These fields identify the test environment only. Product image checks and deployment evidence remain separate.

The upgrade drill uses the three Python package source directories from the pinned UAT-3 commit. A moved tag fails the check. A shallow checkout can use an offline copy prepared from an existing checkout with local UAT-3 history. From that checkout, create a new archive with the following command.

```sh
git archive --format=tar 8fd9cc2e4a316301e0eb1dabf011248db887860d -- \
  packages/workflow-studio-sdk/src packages/workflow-studio-server/src \
  packages/workflow-studio-synthetic/src >.demo-tmp/uat-3.tar
```

Place `uat-3.tar` in the shallow checkout's gate cache under `.demo-tmp/cache-linux/` for the launcher or `.demo-tmp/cache/` for a direct run. Both paths verify the file names and contents against the fixed package digest before using them. Missing or changed history without a verified local copy fails qualification. No gate step fetches historical source.

The upgrade drill copies the historical database and anchor journal independently for canvas and Python. Each copy starts with an unresolved draft. A recorded author confirms its origin once and saves the next revision. The same author can read that revision in the other editor, which refuses edits. A different author cannot assign the origin. The main cutover and restore copies retain the original unresolved draft.

The receipt distinguishes two local checks. `historical_seed_guard` records the launcher's refusal to seed a drill directory that already contains a file matching `*.sqlite*`. `sqlite_second_open` records an actual second SQLite open refused while the current process holds the file lock. Historical code runs only against an empty store.

Writer loss and takeover require the separate disposable PostgreSQL stage. In [the storage contract](../../storage_tests/pg_contract.py), the cut-connection checks verify rollback of the interrupted transaction, refusal of later writes by the old owner and lease acquisition by a standby. In [the pricing recovery checks](../../storage_tests/pg_pricing_recovery.py), the successor publishes under a new claim epoch and a late settlement from the previous owner cannot change the signed records. A SQLite upgrade receipt alone gives no PostgreSQL takeover or mixed-version deployment assurance.

## The parts, in the order they run

| Part | What it checks |
|---|---|
| `toolchain` | The tools above are there, Node is 24, and the browser path works |
| `environment-values` | No release file holds an environment value, by name or content (WK-10). It prints a class and a path, never the value |
| `sync` | `uv sync --frozen`: the locked Python environment installs |
| `browser-files` | The 18 `*.browser.mjs` files are exactly the 14 checks, two rehearsals, the walk-through and the breakage check that the script names |
| `dependency-check` | `scripts/security/check_local_dependencies.py` |
| `secret-scan` | `gitleaks` over the release files |
| `npm-ci`, `ui-build` | The interface installs from its lock file and builds |
| `client-compile`, `client-drift` | The TypeScript client compiles, and its committed output matches |
| `api-docs`, `guides`, `sdk`, `wheelhouse` | What the tests need and no command list records: the API reference, the two guides as static pages beside it (`scripts/build_guides.py`), the SDK packages, and the folder of locked wheels |
| `q01`, `invoice-workers` | All 40 installed application cases and all four synthetic invoice worker cases using the same SDK packages and locked wheels |
| `seeded-guide` | The installed CLI and SDK guide on a disposable seeded workspace, including shutdown and port release |
| `studio-upgrade` | Offline upgrade from the pinned UAT-3 packages, then restart, stale restore and replay checks |
| `pytest` | The whole Python run, the Finance desk's tests included. The count is held against `scripts/gate_baseline.json` |
| `mypy`, `ruff-lint`, `ruff-format` | Type, lint and format findings, kept by file and rule |
| `baseline-trust` | Kept findings may only shrink against accepted history |
| `gate-selftest` | The gate's own entry scripts, run against fake tools |
| `ui-tests`, `client-tests` | The interface tests and the client tests, counted |
| `type-list`, `type-parity`, `generated-files`, `api-docs-check`, `guides-check` | Every generated file is built again and compared. A difference fails; nothing is written. `guides-check` also fails a link in the guides that points at nothing |
| `browser-<name>` | The 14 browser checks. Thirteen run directly with Node, and the Access keyboard check starts a fresh local Studio |
| `pricing-rehearsal`, `type-rehearsal-<type>` | The two rehearsals |
| `walk-seed`, `walkthrough` | The six-role walk-through on a seeded workspace |
| `breakage-<type>` | With `--breakage`: screens are broken on purpose and the rehearsal must fail at the step declared for each |

The documents are part of `pytest`: `studio_tests/test_doc_links.py` fails if a link in a maintained document does not resolve. To check them alone, run `python scripts/check_doc_links.py`, which reads the files git tracks and prints each broken link with its file and line.

## The image check

`scripts/gate_image_check.sh --port N` builds the image, starts it on `127.0.0.1`, and checks that the health route answers 200, that an anonymous API call is refused with 401, that the screens' files and the five API reference files are in the image, that every file of the SDK's source package is in it as the source holds it, and that it holds no restricted path. It removes every container it made, whether or not the checks pass. It needs a container engine.

## What a failure means

- A new lint, format or type finding fails the part. The findings that are kept are recorded by file and rule in `scripts/gate_baseline.json`, and that record may only shrink.
- A test count below the recorded one is a difference to explain before anything builds on it. A skipped or deleted test is never the explanation.
- A difference in the numbers on your machine, before you changed anything, is a stop: report it to the release owner.
- `environment-values` or `secret-scan` failing is a stop, and the report says where, never what.
