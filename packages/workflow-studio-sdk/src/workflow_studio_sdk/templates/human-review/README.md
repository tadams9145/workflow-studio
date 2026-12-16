# Review a synthetic quote

This starter reads a synthetic quote, waits for a separate reviewer, and saves
the exact reviewed recommendation after approval. The bundle includes an
available quote (`REQ-001`) and a stale source (`REQ-STALE`).

## Validate and rehearse

Install the matching Workflow Studio SDK Python wheel in a Python 3.12 environment. Use
the matching `workflow-studio-server` wheel and its offline dependencies for local
rehearsal and Studio. Run these commands from the starter directory.

```sh
workflow-studio doctor
workflow-studio validate workflow.bundle.json
workflow-studio test
```

The bundle cases verify that the fresh quote waits for review and the stale
source blocks before review. The companion `review-cases.json` suite uses
separate author and reviewer sessions to test approval, rejection, stale
evidence after approval, restart after a committed decision, and a lost
decision response with replay. All cases use disposable databases and synthetic
fixtures. Use `--review-cases` to select a companion suite for another bundle.
Successful approval, restart, and replay cases verify that the result receipt
contains the reviewed fields. Rejection and stale-evidence cases verify that no
result was saved.

Run the additional fault and branch fixtures explicitly:

```sh
workflow-studio test workflow.bundle.json --review-cases fault-cases.json
workflow-studio test branch-workflow.bundle.json
```

The submission-fault report shows `application_outcome` and
`admitted_before_replay`. A timeout can leave the application uncertain even
when the test fixture knows exactly where the interruption occurred. Explicit
replay reuses the same intent and verifies that only one run was admitted.

## Prepare the draft

Run the following command from this starter directory. Plain `dev` imports
`workflow.bundle.json` as a draft. Use a separate workspace for the certified
types exercise, since `--seeded` skips startup imports.

```sh
workflow-studio dev --port 8788
```

Leave this terminal open. The server prints temporary synthetic access codes.
Each step below uses its own identity. Keep the codes out of arguments, files
and recordings. Run the following snippets from the starter directory in a
second terminal with the same Python environment activated.

## Review and release

1. As the release owner, check `starter.quote.v1` in the bundle. It is a
   synthetic quote lookup. If you approve the operation, use the release
   owner's code at the hidden prompt.

```sh
python - <<'PYTHON'
from getpass import getpass
from workflow_studio_sdk import Client

with Client.loopback("http://127.0.0.1:8788") as owner:
    owner.sign_in_fixture(getpass("Release owner code: "), expected_subject="release-owner")
    print(owner.approve("starter.quote.v1")["status"])
PYTHON
```

2. As the developer, review the draft and the offline test results. Submit
   revision 1 with the developer's own code, then hand the release ID and
   digest to the independent owner.

```sh
python - <<'PYTHON'
from getpass import getpass
from workflow_studio_sdk import Client

with Client.loopback("http://127.0.0.1:8788") as author:
    author.sign_in_fixture(getpass("Developer code: "), expected_subject="developer")
    release = author.submit_for_activation("human-review-starter", 1)
    print(release["id"], release["digest"])
PYTHON
```

3. As the release owner, review the submitted version in Studio at
   <http://127.0.0.1:8788>. If you accept it, activate that exact ID in Bash.

```sh
read -r -p 'Release ID: ' RELEASE_ID
read -rs -p 'Release owner code: ' OWNER_CODE
printf '\n'
printf '%s\n' "$OWNER_CODE" | workflow-studio activate "$RELEASE_ID" --origin http://127.0.0.1:8788 --access-code-stdin
unset OWNER_CODE
```

## Submit as a requester

Choose Python or TypeScript. In Bash enter the active release ID and the
requester's code from this process. Both examples require the requester
identity on standard input for every command.

```sh
read -r -p 'Active release ID: ' RELEASE_ID
read -rs -p 'Requester code: ' REQUESTER_CODE
printf '\n'
printf '%s\n' "$REQUESTER_CODE" | python consumer.py http://127.0.0.1:8788 submit "$RELEASE_ID" quote-python-001
```

For TypeScript, use Node 24, install the matching supplied tarball and use a
separate request key. Set the same two Bash variables if you skipped Python.

```sh
npm install --offline --ignore-scripts --no-audit --no-fund /path/to/workflow-studio-client-1.0.0.tgz
printf '%s\n' "$REQUESTER_CODE" | node consumer.mts http://127.0.0.1:8788 submit "$RELEASE_ID" quote-node-001
```

Keep the key, release and inputs together. If the acknowledgement is lost,
use the original requester and identical key, release and inputs. For Python
add `--recovery` to the submit command. For TypeScript replace `submit` with
`replay`. Each command prints the run ID and status.

## Review and inspect

A separate reviewer signs in at <http://127.0.0.1:8788> with the reviewer's
code and decides the waiting quote. As the original requester, inspect that
run with your chosen consumer.

```sh
read -r -p 'Run ID: ' RUN_ID
printf '%s\n' "$REQUESTER_CODE" | python consumer.py http://127.0.0.1:8788 inspect "$RUN_ID"
# For TypeScript use this command instead.
printf '%s\n' "$REQUESTER_CODE" | node consumer.mts http://127.0.0.1:8788 inspect "$RUN_ID"
unset REQUESTER_CODE
```

Stop the foreground Studio with Ctrl-C to release the port and remove its
temporary workspace.
