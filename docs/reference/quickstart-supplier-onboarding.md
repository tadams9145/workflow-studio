# Run a synthetic supplier onboarding review

A requester chooses a fictional supplier record and enters proposed annual
spend in whole US dollars. Studio reads the supplier's region, risk tier, and
document status from a small set of sample records. A versioned rule recommends
standard review, enhanced review, or return for missing documents. The reviewer
reads the evidence and can choose a different outcome from the recommended route.

Missing documents take priority. With complete documents, elevated risk, the
south region, or spend of at least $25,000 calls for enhanced review. Other
requests receive a standard review recommendation. An optional scripted brief
shows up as a draft in the review packet. If the reviewer approves the request,
the saved result contains the reviewed request, registry fields, and recommended
route. It contains no draft.

## Install the SDK

Start with Python 3.12 and uv on your path. The presenter supplies a new folder
containing `vendor/` with both Studio wheels and their pinned third-party
dependencies for your operating system. [The pricing quickstart](quickstart-pricing-review.md#prepare-the-local-wheels)
says how the presenter prepares them. Nothing is downloaded when you install.

```sh
uv venv --offline --python 3.12 .venv
uv pip install --offline --no-index --find-links vendor --python .venv/bin/python vendor/workflow_studio_sdk-*.whl vendor/workflow_studio_server-*.whl
export PATH="$PWD/.venv/bin:$PATH"
```

## Start from the SDK

The two wheels include the supplier pack. Run these commands in the same folder,
with the `workflow-studio` command from the environment you just made on your path.

```sh
workflow-studio init supplier-onboarding --template supplier-onboarding
cd supplier-onboarding
workflow-studio validate workflow.bundle.json
workflow-studio test
```

The bundle carries the type definition, the pinned rule, and the operation
fixtures. Validation reads those documents offline. The test command also uses
the local Studio runtime. It runs the requests and exercises the reviewer
decisions in temporary workspaces without opening a listener.

| Case | Recommended route | Reviewer decision |
| --- | --- | --- |
| Standard below threshold | Standard review | Approve |
| At the spend threshold | Enhanced review | Approve |
| Elevated risk | Enhanced review | Approve |
| South region | Enhanced review | Approve |
| Elevated risk with missing documents | Return for missing documents | Return |
| Standard risk with missing documents | Return for missing documents | Return |

Check for `"passed": true` and `"forbidden_attempts": 0`. The six request
scenarios reach `awaiting_review`. The review exercises finish as four
`completed` runs and two `rejected` runs. The CLI checks each saved result's
route for the approved cases. For returns, it reports the recommendation from
the review packet and checks that the run saved no result. The Studio example
cases check the recommended route for all six requests.

## Follow the roles in a local demo workspace

The developer supplies the sample operations and the rule. The release owner
approves them under a separate identity during demo setup. A new revision of the
rule would need its own approval.

The Studio's typed screens now serve this type. An analyst starts the workflow
from the New workflow dialog, runs its example cases, confirms the summary and
submits. The release owner activates the version. A requester fills the request
form and a reviewer decides in the review inbox. The steps below give the same
journey through the local HTTP API, for scripts; use each role's signed-in
session for the corresponding requests. The scripted rehearsal also uses the
API. Through it the rehearsal creates a draft of no certified type as the
developer; saves, tests and publishes a new rule version; reads the stored
evidence it compares the screens with; and shows the Studio's own refusal
behind a control the screen has disabled. The exported worker's request is
approved through the SDK. Several of the changes the rehearsal tries have no
control on the screens at all: connecting blocks differently, removing a
required block, and changing the rule version a block pins.

1. As the analyst, find Supplier onboarding review in
   `GET /api/workflow-types`. Read its form and starter cases at
   `GET /api/workflow-types/supplier-onboarding`. Create your workflow at
   `POST /api/workflow-types/supplier-onboarding/workflows` with a new ID, a name,
   and `"optional": ["draft"]` or `"optional": []`.
2. Read the draft's example cases and summary at
   `GET /api/workflows/{id}/cases?revision=1`. Send the cases and revision to
   `POST /api/workflows/{id}/cases/test`. Check each observed route. You need at
   least three passing cases, including an approval and a return.
3. Read what the workflow reads, who decides, and what it saves. Confirm the
   revision, results digest, and summary digest at
   `POST /api/workflows/{id}/cases/confirm`. Submit the revision at
   `POST /api/workflows/{id}/publish`.
4. As the release owner, read `GET /api/releases/{id}/evidence` and activate that
   release at `POST /api/releases/{id}/activate`. Activation requires the
   analyst's recorded evidence.
5. As the requester, send the form and an idempotency key to
   `POST /api/releases/{id}/requests`. For a standard review, use
   `"form": {"supplier_id": "SUP-DEMO-01", "annual_spend": "24999"}`. To try
   the missing-documents route, use `SUP-DEMO-03` and a new key.
6. As the reviewer, read the waiting packet at `GET /api/reviews/{id}` and
   approve or return it at `POST /api/reviews/{id}/decisions`. Send the packet
   digest, a reason, a decision key, and `"decision": "approve"` or
   `"decision": "reject"`. The requester can read the outcome at
   `GET /api/runs/{id}`.

The developer can call
[`receive_approved(client, inbox_path, run_id)`](../../examples/supplier_onboarding/consumer.py)
with an SDK client signed in to read that run. The example checks the release
and writes one row to a local SQLite inbox only if the reviewer approved the
request, the documents are complete, and the route does not call for return.
It returns `recorded` on the first write and `already_recorded` on a retry.
A run still in progress returns `pending`. If the reviewer returns it, the
consumer returns `returned`. If the reviewer approves a request with missing
documents, the consumer returns `missing_documents` and writes no row.
The example writes no supplier records or purchase orders.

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
request_key = "supplier-review-0001"  # your own key, saved before you call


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

[`build_bundle.py`](../../examples/supplier_onboarding/build_bundle.py) builds the
starter from the same pack Studio offers. The registry, spend threshold, and AI
reply are simulated. The example uses no external records, model calls, or
purchase system.
