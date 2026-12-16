# Add a certified workflow type

Copy [the runnable pack template](example_record.py) into `packages/workflow-studio-server/src/workflow_studio_server/packs/` as a new Python module. Replace the fictional example with your type's ID, terminology, request fields, workflow variants and cases. Studio discovers modules that expose `PACK` at build and startup. Ship the pack as reviewed server code.

1. Define the request fields and how form values become typed inputs. Keep source access in registered, read-only operations. Use fixture operations or a scripted model in examples.
2. Declare one review and one saved result. Bind the same reviewed fields to both blocks and connect the save to the review's approval port. Leave draft text out of rules, decisions and saved fields. List the permitted graph variants in the descriptor and pin their exact operation and rule versions.
3. Supply three to twelve synthetic cases. Include an approval and a return with form values different from the defaults. The rehearsal observes string values that appear in both the review packet and saved fields. Give it time-independent requests and at least one expected value per case. For an example with a rule and an optional AI draft, see [supplier onboarding](../../packages/workflow-studio-server/src/workflow_studio_server/packs/supplier_onboarding.py).
4. Generate the starter from the same pack and package it with the SDK. If you change the type ID, change the destination folder to match. Regenerate the type list with `scripts/build_certified_types.py` when adding a reserved workflow ID. The generic rehearsal requires a type that permits a separately named workflow. Reserved types use a dedicated rehearsal.
5. Complete the [certification and scope checklist](checklist.md), including both positive and refusal tests. Submit the version with passing cases so a separate release owner can activate it.

## Declare a scoped synthetic type

The [invoice example](invoice-discrepancy.md) uses the standard graph, three fixture
reads and a bounded rule. Its [pack](../../packages/workflow-studio-server/src/workflow_studio_server/packs/invoice_discrepancy.py)
shows how to add record scope without adding a form field for the department.

1. Use `PackPolicy()` for an ordinary unscoped graph. The `finance` and `source`
   admission modes belong to installed domain adapters. A new synthetic type uses
   `generic`. Put the declaration on `TypePack.policy`.
2. For scoped records, supply both `ScopeKind(name, values)` and
   `FixtureRecord(operation, key, unique=True)`. The operation must accept one
   required string ID from the request and return a declared scope value in every
   fixture. Every variant must bind the same ID. Set `unique` only if a second
   submission of that record must be refused across workflows and versions.
3. Supply `policy_digest=policy.fingerprint(operations, observed)` on the
   `CertifiedType`. The descriptor already pins the graph and rule versions. This
   field binds the admission policy, fixture digests and observation paths and
   choices to the same pin. Keep the exact pack available to authorize historical
   requests. All offered versions share a scope name, record key and duplicate
   policy. Their allowed scope values are combined for grants.
4. Declare conditions with the graph's condition nodes or approved bounded rules.
   Declare the result once through the review and save bindings. The kit derives its
   schema from the same projection as the SDK and refuses inconsistent variants or
   observations that cannot be read as strings. Choose top-level observations for
   the generic starter.

## Run the offline checks in CI

Run from the repository root after [setup](../../README.md#build-locally). The first three checks use synthetic examples and local files. The last command requires your own exported contracts and matching consumer lock.

```sh
.venv/bin/python -m workflow_studio_server.pack_conformance invoice-discrepancy --version 1
.venv/bin/python -m workflow_studio_server.pack_conformance supplier-onboarding
.venv/bin/python -m pytest -q studio_tests/test_invoice_discrepancy.py studio_tests/test_invoice_journey.py
.venv/bin/python -m workflow_studio_sdk.cli compare-releases before.json after.json --lock consumer-lock.json
```

The first two commands run the cases of every accepted graph in disposable stores.
The JSON report gives the pin, scope declaration, observations, rules, branches,
projected result and failing case names. Exit 0 means all variants passed, 1 means
a case failed and 2 means the invocation or declaration was refused. A type with
installed execution hooks needs its own qualification. Private cases do not grant
access to workspace requests. Test actual admissions and decisions separately.

Use two exported release contracts for the last command. The optional lock must
pin the baseline. Capture the JSON report and its exit status. A compatible
contract returns 0, a breaking change returns 2 and changes requiring a person to
review behavior return 3. Treat invalid contracts and locks as failures. Inspect
the change codes and paths before upgrading a consumer. A compatible schema alone
does not qualify business behavior or authorize activation.

## Try the unscoped template

Use a disposable clone after setup. These commands add a pack and starter. Start with unused destinations and a clean development shell. The build generates both the API reference and product guides. The packaging check needs its own temporary signing key. Keep shell tracing off.

```sh
cp docs/type-kit/example_record.py packages/workflow-studio-server/src/workflow_studio_server/packs/example_record.py
.venv/bin/python -m workflow_studio_server.packs.example_record --starter \
  packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/example-record
make build
unset STUDIO_STORE_MAC_KEY STUDIO_STORE_MAC_KEY_FILE
STUDIO_STORE_MAC_KEY="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')" \
  .venv/bin/python scripts/build_sdk.py --ui-directory studio-ui/dist --output .demo-tmp/type-kit-sdk
```

### Rehearse the installed packages

Use a matching [release gate](../reference/running-the-gate.md) wheelhouse for this platform and lockfile. Set `WHEELS` to its absolute path. If you need to prepare one, the following commands select the server's locked dependencies. The helper downloads missing wheels from their locked URLs and verifies hashes. Use it only with approved package access. On a restricted VM, have the matching wheelhouse supplied separately.

```sh
WHEELS="$PWD/.demo-tmp/type-kit-wheels"
uv export --offline --frozen --package workflow-studio-server --no-dev --no-emit-workspace \
  --output-file .demo-tmp/type-kit-requirements.txt
.venv/bin/python scripts/gate_support.py wheelhouse \
  --export .demo-tmp/type-kit-requirements.txt --out "$WHEELS" --cache .demo-tmp/wheel-cache
```

Use a new output directory for each build. If installation reports a missing dependency, check the lockfile and platform used to assemble the wheels. Configure [headless Chrome](../TESTING.md), choose a free port and use a new evidence directory. Keep both store key settings unset so each disposable workspace creates its own key.

```sh
BROKER_MODEL_ADAPTER=scripted .venv/bin/python scripts/type_demo_rehearsal.py --type supplier-onboarding --type example-record \
  --artifacts .demo-tmp/type-kit-sdk --wheelhouse "$WHEELS" --port 8817 \
  --evidence .demo-tmp/type-kit-rehearsal
```

The rehearsal installs the starter in a clean environment and exercises each type in its own synthetic workspace. It reports absent rule or draft checks as inapplicable.
