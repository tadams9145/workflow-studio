# TypeScript application worker

Use Node 24. Obtain @workflow-studio/client version @SDK_VERSION@ from the
private feed. Verify the checksum and signed provenance in the release receipt.
Until the feed is available, obtain the tarball from the signed pipeline
artifacts and place it in `vendor/` as the dependency named in `package.json`.

```sh
npm install --offline --package-lock-only --ignore-scripts
npm ci --offline --ignore-scripts
npm test
```

Keep the generated dependency lock with its package integrity hash. To install
from the private feed, replace the bundled-file dependency in `package.json`
with the exact verified version. Use only that feed, keep the lock generated
from it, and use `npm ci --ignore-scripts` to enforce package integrity.

Run `check-lock` offline. For each other command, pipe a current application
token on standard input. Replace the example origin and caller, and use a
source ID that exists in the selected environment. Use the printed request
key for recovery and consumption.

```sh
node worker.mjs check-lock
node worker.mjs --origin https://studio.example.invalid check-release
node call.mjs --origin https://studio.example.invalid --database worker.sqlite --caller example-app --id-field @ID_FIELD@ "$SOURCE_ID"
node worker.mjs --application --origin https://studio.example.invalid --database worker.sqlite --caller example-app recover --key "$REQUEST_KEY"
node worker.mjs --application --origin https://studio.example.invalid --database worker.sqlite --caller example-app consume --key "$REQUEST_KEY"
```

For a long-running integration, pass a token provider to
`Client.application(origin, { token })`. Construct it with your identity
library's workload identity or client credential adapter and request the API's
application scope. Reuse the worker's `execute` function for durable
submission, observation, explicit replay and consumption.
