# Run a synthetic pricing review

## Pricing review version 2

Build the Studio UI and SDK artifacts, then run the local rehearsal with a wheelhouse and a
headless Chromium executable. The rehearsal installs both wheels in an empty environment.
The developer creates a `pricing-review@2` workflow with the installed Python SDK, runs and
confirms its cases, and submits it for a separate release owner to activate. The project Studio
exports to the developer uses a fixture source request ID. After a separate reviewer approves,
the generated worker records the result once, even if the developer repeats the request or
consumes it again. The browser part follows a second workflow through approval, return and
the analyst's run history.

```sh
python scripts/pricing_v2_journey.py --freshness --port 8825 \
  --artifacts "$SDK_ARTIFACTS" --wheelhouse "$LOCAL_WHEELHOUSE" \
  --evidence .demo-tmp/pricing-v2-local
```

Set `STUDIO_BROWSER_EXECUTABLE` to the local Chromium binary before running the rehearsal.
The freshness check ages a pending packet on a synthetic clock. A response with the same old
source timestamp leaves it undecidable and the worker records zero effects. A fresh source
response allows the reviewer to decide the packet and the worker records one effect.
The result files contain synthetic evidence. The temporary workspaces and the loopback
server close afterward.

### With token sign-in

```sh
python scripts/pricing_v2_token_journey.py --port 8826 \
  --evidence .demo-tmp/pricing-v2-token
```

This runs the hosted Studio with `entra-token` sign-in on a loopback port, with no fixture
identity. Each person signs in through the interface's code flow. A synthetic identity provider,
answered inside the browser run, returns a token signed with the test suite's synthetic key.
Version 2 runs on a configured synthetic broker: lane 9A's mock source with lane 9I's scripted
extraction. The release owner approves the shipped parts. In the Access view, the release owner
grants each person and the calling application one division and registers the application for
the workflow. Then the analyst releases the workflow, the requester sends one request in scope
and one outside it, and the reviewer downloads the attachment and approves. A last check shows
that the application and the analyst cannot read request content. No tenant, key service,
source or model is reached, and tokens are never written to the evidence folder.

## Original pricing quickstart

Start with Python 3.12 and uv on your path. The presenter supplies a new folder containing `vendor/` with both Studio wheels and their pinned third-party dependencies for your operating system. The commands below need only those local files. On the development Mac, source `.demo-tmp/environment.sh` in the repository before entering the new folder to select the repo-local tools.

```sh
uv venv --offline --python 3.12 .venv
uv pip install --offline --no-index --find-links vendor --python .venv/bin/python vendor/workflow_studio_sdk-*.whl vendor/workflow_studio_server-*.whl
.venv/bin/workflow-studio init pricing-review --template pricing-review
cd pricing-review
../.venv/bin/workflow-studio test
```

The command imports and activates the starter in a temporary workspace, registers the cited synthetic requests, and runs the independent reviewer decisions. The rehearsal generates a fresh source timestamp and matching citation at execution. The Studio uses its current clock to check freshness. The three `cases` reach `awaiting_review`. In `review_cases`, the above-reference request is `approved` and the below-reference and in-flight OPA requests are `returned`. The corresponding raw run statuses are `completed` and `rejected`. The above-reference run's saved result contains the deterministic findings. Its scripted AI draft appears in the review packet. Compare each observed route with the expected routes in the table below. A successful rehearsal reports `"passed": true` and `"forbidden_attempts": 0`.

| Case | Expected rule route | Expected review outcome |
| --- | --- | --- |
| Above reference | route | approved |
| Below reference | return | returned |
| In-flight OPA | return | returned |

The reviewer is a separate fixture identity within the rehearsal. The developer runs the CLI commands and reads their results. Everything runs in-process without a listener or cloud account.

## If a submission loses its answer

This applies when you submit from code to a running local Studio, as in
[the setup instructions](../../README.md). Before you call, keep three things
together: the ID of the active version (`release_id`), the request's inputs, and
a request key that you choose, 8 to 80 letters, digits, hyphens or underscores.
Studio returns the same run for the same key and inputs, never a second one.

```python
from workflow_studio_sdk import Client, StudioRequestError

release_id = "rel_..."  # the active version's ID, shown on its page in Studio
inputs = {...}  # the request, in the fields the workflow asks for
request_key = "pricing-quote-0001"  # your own key, saved before you call


def send(studio, *, recovery=False):
    return studio.submit_run(release_id, inputs, key=request_key, recovery=recovery)


with Client.loopback("http://127.0.0.1:8788") as studio:
    try:
        run = send(studio)
    except StudioRequestError as error:
        print(error.code, error.outcome)
        raise
```

`error.outcome` says what is known. `rejected` means Studio refused the request
and saved nothing: fix the cause named by `error.code`. `unknown` means the
answer was lost or came back malformed, so the request may or may not have been
accepted. Open **Run history** in Studio and look for the run before you do
anything else. If there is none, send the same request again with
`send(studio, recovery=True)`, which uses the same key, the same release and the
same inputs, and sets the recovery flag (`recovery=True`).

If Studio had accepted the first attempt, you get that run back, even if the
version has been suspended since. If it had not, the version must be active
again for the resend to succeed.

**A refusal may never clear.** A refusal such as `release_inactive` means the
version is suspended or retired. It clears only if a release owner restores and
activates the version, and that may never happen. During recovery the same
refusal is reported as `unknown`, because Studio cannot tell you whether the
first attempt was accepted. Resending the same key does not change that, so do
not retry in a loop. Ask the release owner whether the version is coming back.
If it is not, stop, and give the key up as below.

To see where a key stands, use `studio.get_request_status(request_key)`. It says
whether Studio accepted a run for the key, and which run, or that it holds nothing
for the key. If no run was accepted and you will not try again, give the key up
with `studio.give_up_request(request_key)`. The command line does the same with
`workflow-studio request-status KEY` and `workflow-studio give-up KEY`, each with
`--origin` and `--access-code-stdin`. A key can be read and given up only by the
caller that sent it.

## Prepare the local wheels

The presenter builds the matching Studio wheels using `scripts/build_sdk.py`. From the repository root, prepare third-party wheels once with Python 3.12 and the lockfile. This package preparation needs access to the package index.

```sh
mkdir -p .demo-tmp/wheelhouse
uv export --offline --frozen --package workflow-studio-server --no-dev --no-emit-workspace --output-file .demo-tmp/demo-requirements.txt
python3.12 -m pip --isolated --disable-pip-version-check --no-cache-dir download --only-binary=:all: --require-hashes --no-deps --dest .demo-tmp/wheelhouse --requirement .demo-tmp/demo-requirements.txt
```

Copy the two Studio wheels and the files in `.demo-tmp/wheelhouse/` to the participant's `vendor/` folder. To verify the quickstart from scratch, run `.venv/bin/python scripts/pricing_quickstart_check.py --artifacts <build-output>`. The check creates a fresh virtual environment and an empty package cache, runs the commands above, and verifies all three expected routes and outcomes.
