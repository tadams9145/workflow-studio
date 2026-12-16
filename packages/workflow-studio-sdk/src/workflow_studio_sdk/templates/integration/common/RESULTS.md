
## Check the result offline

Each key in `example-result.json` names a publish step. Its value shows
the expected shape of `result.fields` for that step. The examples use
synthetic values and declared enum choices. The actual values depend on
the request, the workflow and any review.

Run the tests in [BACKEND.md](BACKEND.md) to check each example against
the pinned client. The tests simulate a completed run, then add an
undeclared field and check that the client refuses the changed result.
They run offline and make no submission or approval.
