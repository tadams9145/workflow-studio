# Fictional support logic consumer walkthrough

Choose support queue calculates the remaining response time from the input age and
uses the tier, severity and remaining time to propose a queue. Ticket intake
requires an independent review before publication. Ticket reassignment publishes
a synthetic recommendation directly. The Division probe records a typed
divide-by-zero failure without creating a review packet.

| Workflow | Rule | Unseen input | Expected result |
| --- | --- | --- | --- |
| Ticket intake v1 | 60-minute target | Age 31, standard, normal | Standard, 29 minutes, within target |
| Ticket intake v2 | 45-minute target | Age 52, standard, normal | Urgent, −7 minutes, target elapsed |
| Ticket reassignment v1 | 60-minute target | Age 52, standard, normal | Standard, 8 minutes, within target |
| Division probe | Half-even to two decimal places | 7.00 divided by 0.00 | Blocked, `divide_by_zero`, no review or result |
| Guarded division | Skip division when the denominator is zero | 7.00 divided by 0.00 | Null quotient, `needs_information` |

`fixtures.py` contains the serialized policy and hand-entered expectations.
The rehearsal publishes v1 as private, promotes the same immutable version
to shared, and pins it in Ticket reassignment. It tests v2 against the original
expectations, supplies reasons for changed cases and adopts v2 only in Ticket intake.

From this checkout, use a prepared local Python environment with the runtime’s
dependencies, Node 24, the workspace TypeScript compiler, and a built SDK
artifact directory containing the SDK and server 1.0.0 wheels, the 1.0.0 npm tarball and
`SHA256SUMS`. Choose a free loopback port before running the rehearsal.

```sh
.venv/bin/python scripts/custom_logic_package_check.py \
  --artifacts /absolute/path/to/artifacts --port 18876
```

The script verifies the archive checksums, physically installs the local packages
outside the checkout and starts a temporary Studio process on that port. It
downloads the projects exposed by Studio’s Integration Workbench endpoint and
runs the downloaded files without edits. A developer submits each version,
a release owner activates it, a requester submits inputs and a reviewer decides
the review. Each role signs in separately with its synthetic code. The script
passes codes on standard input, stops Studio and verifies that the port is free.

The report records the SHA-256 of every downloaded file, release and definition
digests, run IDs and outcomes. Each generated worker persists the release,
request key, input and server run ID. The intake v2 check drops an actual 202
acknowledgement after acceptance, restarts the consumer and recovers the original
run by key. The server admits one run, and repeated consumption records one local
effect. The same projects also exercise independent approval, rejection,
inspection and the Division failure.

### Run a downloaded project

In Studio, open **Ticket intake**, select its active version in **Integrate
this workflow**, and choose a project language. **View generated example** shows
the same worker and workflow source included in **Download project**. Keep each
release's files and SQLite database in its own directory.

1. Save `{"age_minutes":31,"severity":"normal","contract_tier":"standard"}` as
   `unseen.json` for Ticket intake v1. For v2 use age 52.
2. Open the downloaded project directory. With the local SDK wheel installed,
   run the Python commands below. For TypeScript, use `node worker.mjs` in place
   of `python worker.py` after installing the local npm tarball. Replace
   `http://127.0.0.1:18876` with the running Studio origin. Supply the current
   synthetic requester code on standard input for each command.

   ```sh
   python worker.py --origin http://127.0.0.1:18876 --database worker.sqlite submit --key intake-approve-01 --input unseen.json
   python worker.py --origin http://127.0.0.1:18876 --database worker.sqlite inspect --key intake-approve-01
   ```

3. The worker reports `awaiting_review` and the run ID. Sign into Studio as the
   independent reviewer, open that run's review, and approve the exact fields
   with a reason. Use the requester code to run the following twice. The
   first consumption records the approved result in the local worker database.
   The second reports `effect_recorded: false` for the same run ID.

   ```sh
   python worker.py --origin http://127.0.0.1:18876 --database worker.sqlite consume --key intake-approve-01
   ```

4. Submit the same input with a distinct key, `intake-reject-01`. Reject that
   run as reviewer and then inspect or consume as requester. The original
   rejected run remains inspectable and records no local effect.
5. If a submission returns `unknown`, preserve the generated project's
   SQLite database. With the same requester and origin, use
   `recover --key intake-approve-01` to look up the accepted run. If the
   outcome remains unknown, `replay --key intake-approve-01` checks again and
   can resend the saved intent under the original key.

Add `--retain-projects /absolute/path/to/new-directory` to keep each exact
download, its ZIP and the file hashes.

### Preview the seeded workflows in Studio

From the checkout root, use `preview.py` with the UI build you intend to
review. Configure a [local store signing key](../../docs/security/store-key-provider.md)
and keep it available when reopening this database. The script requires a new
database path and an unused loopback port. It prints the active release IDs.

```sh
preview_dir=$(mktemp -d /tmp/workflow-studio-logic-preview.XXXXXX)
PYTHONPATH="$PWD" .venv/bin/python examples/custom_logic/preview.py \
  --ui-directory /absolute/path/to/final/ui --port 18877 \
  --database "$preview_dir/studio.sqlite" --upgrade-intake
```

Open [Studio preview](http://127.0.0.1:18877) after the terminal reports it is
listening. Use the developer code to inspect the Python-authored drafts in
Builder. Use the requester and reviewer codes for separate submissions and
decisions. Press Ctrl-C when you finish. Omit `--upgrade-intake` to start with
intake v1. Add `--seed-only` to create the database without listening.

Each newly seeded database has its own release IDs. Use the IDs printed for
that specific database when selecting versions or reopening a generated project.
To reopen the same disposable database after stopping Studio, start the
foreground server explicitly against that database and the same UI build.
Existing release and run IDs remain valid, and the restarted server prints new
synthetic access codes.

```sh
.venv/bin/python -m workflow_studio_server.server --review-fixtures \
  --ui-directory /absolute/path/to/final/ui --port 18877 \
  --database "$preview_dir/studio.sqlite"
```
