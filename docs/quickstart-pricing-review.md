# Run a synthetic pricing review

Start with Python 3.12 and uv on your path. The presenter supplies a new folder containing `vendor/` with both Studio wheels and their pinned third-party dependencies for your operating system. The commands below need only those local files. On the development Mac, source `.demo-tmp/environment.sh` in the repository before entering the new folder to select the repo-local tools.

```sh
uv venv --offline --python 3.12 .venv
uv pip install --offline --no-index --find-links vendor --python .venv/bin/python vendor/eva_workflow_sdk-*.whl vendor/eva_workflow_dev-*.whl
.venv/bin/eva-workflow init pricing-review --template pricing-review
cd pricing-review
../.venv/bin/eva-workflow test
```

The command imports and activates the starter in a temporary workspace, registers the cited synthetic requests, and runs the independent reviewer decisions. The rehearsal generates a fresh source timestamp and matching citation at execution. The Studio uses its current clock to check freshness. The three `cases` reach `awaiting_review`. In `review_cases`, the above-reference request is `approved` and the below-reference and in-flight OPA requests are `returned`. The corresponding raw run statuses are `completed` and `rejected`. The above-reference run's saved result contains the deterministic findings. Its scripted AI draft appears in the review packet. Compare each observed route with the expected routes in the table below. A successful rehearsal reports `"passed": true` and `"forbidden_attempts": 0`.

| Case | Expected rule route | Expected review outcome |
| --- | --- | --- |
| Above reference | route | approved |
| Below reference | return | returned |
| In-flight OPA | return | returned |

The reviewer is a separate fixture identity within the rehearsal. The developer runs the CLI commands and reads their results. Everything runs in-process without a listener or cloud account.

If an SDK submission loses its answer, check run history and keep the original
release, inputs, and key. If the admission still needs recovery, use
`studio.submit_run(release_id, inputs, key=request_key, recovery=True)`.
A first refusal such as `release_inactive` reports `rejected`. A refusal
during recovery reports `unknown`. Keep the original key, avoid starting a
fresh request, and check run history or retry with the same key later.

## Prepare the local wheels

The presenter builds the matching Studio wheels using `scripts/build_sdk.py`. From the repository root, prepare third-party wheels once with Python 3.12 and the lockfile. This package preparation needs access to the package index.

```sh
mkdir -p .demo-tmp/wheelhouse
uv export --offline --frozen --package eva-workflow-dev --no-dev --no-emit-workspace --output-file .demo-tmp/demo-requirements.txt
python3.12 -m pip --isolated --disable-pip-version-check --no-cache-dir download --only-binary=:all: --require-hashes --no-deps --dest .demo-tmp/wheelhouse --requirement .demo-tmp/demo-requirements.txt
```

Copy the two Studio wheels and the files in `.demo-tmp/wheelhouse/` to the participant's `vendor/` folder. To verify the quickstart from scratch, run `.venv/bin/python scripts/pricing_quickstart_check.py --artifacts <build-output>`. The check creates a fresh virtual environment and an empty package cache, runs the commands above, and verifies all three expected routes and outcomes.
