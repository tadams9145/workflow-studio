# Python application worker

Use Python 3.12. Use the private package feed's signed release receipt and
hash-pinned dependency lock. Until the feed is available, obtain the wheel and
locked dependencies from the signed pipeline artifacts. Verify their provenance
and checksums before installation. Place the files in `vendor/`.

```sh
python -m venv .venv
. .venv/bin/activate
uv pip compile --offline --no-index --find-links vendor --generate-hashes requirements.txt -o install-lock.txt
python -m pip install --no-index --find-links vendor --require-hashes -r install-lock.txt
python -m unittest test_worker
```

The installation lock must include the exact SDK version in
`requirements.txt` and all of its dependencies. With the private feed, install
the same lock with hash checking enabled and configure only that feed as the
package source. Keep the installation lock alongside `consumer-lock.json`,
which verifies the workflow release.

Run `check-lock` offline. For each other command, pipe a current application
token on standard input. Replace the example origin and caller, and use a
source ID that exists in the selected environment. Use the printed request
key for recovery and consumption.

```sh
python worker.py check-lock
python worker.py --origin https://studio.example.invalid check-release
python call.py --origin https://studio.example.invalid --database worker.sqlite --caller example-app --id-field @ID_FIELD@ "$SOURCE_ID"
python worker.py --application --origin https://studio.example.invalid --database worker.sqlite --caller example-app recover --key "$REQUEST_KEY"
python worker.py --application --origin https://studio.example.invalid --database worker.sqlite --caller example-app consume --key "$REQUEST_KEY"
```

For a long-running integration, pass a token provider to
`Client.application(origin, token_provider)`. Construct it with your
identity library's workload identity or client credential adapter and request
the API's application scope. Reuse the worker's `execute` function for
durable submission, observation, explicit replay and consumption.
