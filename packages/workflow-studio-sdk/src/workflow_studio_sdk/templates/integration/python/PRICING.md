
## Submit a pricing request

The pricing review accepts a request only while its cited source is at most
1,800 seconds old, so the fixed `example-input.json` is refused as stale.
Use `pricing_request.py` in place of `worker.py submit`. It copies the example
under a new synthetic case ID with the current time and a matching citation,
saves that request under your key, registers the case and submits it.

```sh
python pricing_request.py --origin http://127.0.0.1:8788 --database worker.sqlite --key quote-001
python worker.py --origin http://127.0.0.1:8788 --database worker.sqlite consume --key quote-001
```

Each command reads the developer's synthetic access code from standard input.
The first reports `awaiting_review`. A reviewer, signed in separately, decides
it in Studio within the same 1,800 seconds. `consume` then records the approved
result once. Running either command again with the same key reopens the same
case and run. If the first command reports `unknown`, use `worker.py replay`.
