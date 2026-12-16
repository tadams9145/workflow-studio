# Release pipeline

Verify the managed agent pool, federated connections, approvals, trigger settings and feeds with the DevOps owner. Keep release stages off until authorized. See [development switches](#development-integration-switches).

## What is here

| File | What it is |
|---|---|
| `release-stages.yml` | A stages-level template: build, check, component list, scan, push by digest, sign, verify; then development, test and production; then packages on a release tag |
| `templates/deploy-stage.yml` | One environment's deployment, in a fixed order that a test holds |
| `templates/arm-deploy.yml` | One Bicep template: builds its parameter file, previews, stops on a change outside the group, then deploys |
| `templates/verify-images.yml` | Checks each image's signature against the committed public key |
| `templates/run-job.yml` | Starts `migrate` or `rotate-key` and waits |
| `environment.yml` | A manual pipeline for pass 1 of one environment |
| `scripts/build_release_image.sh` | Builds the Dockerfile's `production` target once and qualifies the local image id with 7H's checker |
| `scripts/push_release_image.sh` | Pushes that qualified id, reads back the registry manifest digest and binds the two |
| `scripts/dry_run_release_build.py` | Runs the two scripts by hand with synthetic stand-ins for Docker, the checker and the signer, to show what they do. Not a test, and not hosted proof |
| `scripts/pipeline_support.py` | The decisions, in Python and tested: digest check, id and binding checks, preview guard, parameter builder, smoke check, provenance |
| `signing/README.md` | Where the signing key's public half goes, and the rule for it |

## How the root pipeline includes it

The root `azure-pipelines.yml` conditionally includes the release stages.

```yaml
  - ${{ if eq(parameters.releaseStages, true) }}:
      - template: pipelines/release-stages.yml
        parameters:
          agentPool: ${{ parameters.agentPool }}
          developmentConnection: ${{ parameters.developmentConnection }}
          # ... testConnection, productionConnection and the three variable groups, the same way
```

The gate's token boundary is untouched: the build service's token is read by one step, the lookup, and by nothing the include adds. A test holds both. The root file's `Gate` stage and the variable `gatePort` must keep their names: these stages use both.

## Variables

Each environment has a variable group of the same shape. It holds identifiers and names, never a secret. A value that must be secret does not exist in this design: sign-in is by federated service connection, and the only key is used in a vault and never read.

| Variable | In | What it is |
|---|---|---|
| `REGISTRY_NAME`, `REGISTRY_LOGIN_SERVER` | each group | The environment's own registry |
| `DEVELOPMENT_REGISTRY_NAME`, `DEVELOPMENT_REGISTRY_LOGIN_SERVER` | test and production | Development's registry, which a release is copied from by digest. Their connection may read it and do nothing else there (SE-09) |
| `RESOURCE_GROUP` | each group | The one resource group the connection may deploy into. A preview that touches another group stops the run |
| `PLATFORM_MANAGED_RESOURCE_GROUP` | each group | The group the container platform makes beside the program's (07 section 7, rule 3). The one expected exception |
| `IDENTIFIERS_FOUNDATION_JSON`, `IDENTIFIERS_APPLICATIONS_JSON` | each group | One JSON object each: the parameters of `foundation.bicep` and of `applications.bicep` that have no default and are not a switch in `deploy/platform/parameters/<environment>.json`. `phase` and `images` are not here: the run supplies them |
| `MIGRATE_JOB_NAME`, `ROTATE_KEY_JOB_NAME` | each group | The two jobs' names, as the first pass was given them |
| `SMOKE_BASE_URL`, `SMOKE_AUDIENCE` | each group | The front door, and the audience of the environment's registration |
| `REHEARSAL_EXPECTATIONS_JSON` | development only | Independent record of four previously completed synthetic decisions, described below |
| `SIGNING_VAULT_NAME`, `SIGNING_KEY_NAME` | development's group only | The pipeline's vault and its key. No deployment needs them |
| `NPM_FEED_URL` | development's group | The private feed's address for the client package, when there is one |
| `PYPIRC_PATH` | set by the feed task | Where the Python feed's sign-in file is written, when there is a feed |
| `System.JobAttempt` | Azure Pipelines | Separates private-feed task files for each retry of the same build |
| `imagesFile` | set by `templates/deploy-stage.yml` | The images of this run, or of an earlier build when rolling back |
| `eligibleFile` | set by `templates/deploy-stage.yml` | What that environment may copy, verify and deploy: the images of this run, and in production without the mock source (`eligible-images`) |
| `commitFile` | set by `templates/deploy-stage.yml` | The commit those images were built from, recorded beside them as `commit.txt` |
| `bindingsFile` | set by `templates/deploy-stage.yml` | Beside them as `bindings.json`: for each image, the qualified local id and the digest it was pushed as |

## Package verification on a release tag

With no feed name, the signed files remain available as run artifacts. A configured feed requires the exact Azure Artifacts organization and optional project in both the npm registry and Twine upload URL. The signature covers a SHA-256 fingerprint of those destinations. The release job checks the authenticated package managers against them before sending any package.

The release agent needs Twine and npm 11. On a retry the job reads the private Python package index and downloads the exact wheels. It also fetches the published client tarball with a new npm cache. A different SHA-256 for the same version stops the job. Only missing packages are uploaded, then all three are downloaded and checked again before a private-feed pass is recorded. The synthetic wheel stays in the signed files for local development only. A failed readback leaves the feed unverified. Retry the job after resolving any access or availability problem.

## The promotable image and the sandbox image

Two images are built from one Dockerfile and are kept apart.

| | Promotable image | Sandbox and tester image |
|---|---|---|
| Docker target | The explicit `production` target | The default, last target |
| Built by | `scripts/build_release_image.sh`, in this pipeline's first release job, **one build** | `scripts/gate_image_check.sh`, in the root pipeline's `ImageCheck` stage, and by the operator for the sandbox apps and the testers' archive |
| Qualified by | `scripts/check_production_image.py --image-id <local id>`, once, in that job | 6B's check, which starts it and checks health, an anonymous refusal and its files |
| Promoted | By its registry digest, development → test → production, with its signature | Never |

The checker takes the immutable **local image id**, which this pipeline treats as **opaque**: it is checked for its form and nothing else. What it is depends on the engine. On some engines it is the image's configuration digest. On Docker Desktop with the containerd image store, 7H observed that `--iidfile` holds the **local OCI index digest**, which is distinct from the **platform manifest** digest and from the config digest. The registry holds a **manifest digest**, read back explicitly after the push. The two are never equal by rule, so nothing compares them and nothing is derived from one to get the other. The release job instead binds them: it tags the registry name from the qualified id, checks that the tag still resolves to that id just before pushing, reads back exactly one digest of that repository, and records the id beside the digest in `bindings.json`. The **digest** is what is signed, copied, verified and deployed. Every deployment, a roll-back included, checks that the digests it is about to deploy are the ones bound to qualified, production-target images for the commit recorded beside them. No environment builds an image, runs either check, or deploys the default image.

An image slot in `release-stages.yml` names its target. A slot that names anything but `production` stops the run, and the build script has no way to be given another.

## The platform

A workstation, and an agent, may build for another architecture than the release is deployed on. A native arm64 build and its smoke receipt are evidence for that arm64 image and for no other. So:

- The release has one `targetPlatform`, `linux/amd64` by default. It is the platform of the environments, and it is the only thing that says what an image must be.
- The build script asks Docker what the qualified image actually is, writes it down, and **stops** if it is not the target. It is not given a platform on the build command and never cross-builds. On an agent of another architecture the build therefore fails, and the answer is an agent of the target's architecture, or a decision with 7H about building for it explicitly.
- The push script checks the platform again on the tagged image just before it pushes. The platform is recorded in `bindings.json` beside the id and the digest.
- Every deployment, in each environment, a roll-back included, checks that the binding's platform is its own target's. A binding made for another platform is refused, and nothing builds for it.
- The only qualification the promotable image has is the checker's run on **its own local id**, in the job that built it. Nothing reads a receipt, a report or a result from another build, and there is nowhere in the binding to put one.
- That the target is `linux/amd64` for Container Apps is the vendor's documentation as the planning session knew it. It has not been checked here.

## The trusted offline build

For an agent with no route to a package source, `build_release_image.sh` takes two more options, **together or not at all**:

```sh
bash pipelines/scripts/build_release_image.sh --name studio --dockerfile Dockerfile --context . \
  --ids-dir DIR --platform linux/arm64 --offline-cache /absolute/local/cache --ui-platform linux/amd64
```

With them, and only with them, the command Docker receives is exactly:

```sh
docker build --pull=false --network none --platform "$target_platform" \
  --build-context "offline-cache=$offline_cache" \
  --build-arg "STUDIO_PYTHON_BASE=$python_base" --build-arg "STUDIO_UV_BASE=$uv_base" \
  --build-arg "STUDIO_UI_PLATFORM=$ui_platform" \
  --target production --iidfile "$iidfile" -f "$dockerfile" "$context"
```

and without them it is still `docker build --pull=false --target production --iidfile "$iidfile" -f "$dockerfile" "$context"`, with no platform, network, context or build argument. This is the mode 7H built with by hand. What is controlled:

- **The cache** is a trusted local folder the operator supplies. It must be an absolute path of plain characters (letters, digits, `.`, `_`, `-`, `/`), a real folder with no link in any part of it and no `..`, holding `wheels/` and `npm/_cacache/`. A remote address, a base image or a repository is also a valid Docker build context, so none of those can be given: a value with `=`, `,`, `:` or a space is refused before Docker runs.
- **The two base images are pinned by digest** in `pipelines/base-image-pins.json`, which the script reads. They are not options, so a caller cannot pass or alter one. A different pin is a reviewed commit to that file.
- **The platform** is the release target's, passed to the build because the cache was made for it, and what Docker reports for the built image must still equal it. The UI build's platform is the other option, because the cached npm packages are for one platform.
- **The checker, the marker and the binding** are exactly as in the default path.
- **Nothing else can be added.** The script accepts the seven options in its header and no others, has no pass-through, and builds nothing from the environment. In the release the cache and the UI platform are the parameters `offlineCache` and `uiPlatform`, both empty by default, and they reach the script as environment and quoted arguments, never inside script text.

## Studio and the broker are one image

The broker is built from the same repository and the same image as `studio`, started with a different command. So the release has **one slot, one build, one qualification, one signature and one copy** for it, recorded as `studio`. Only when a deployment's templates are given their images does the broker get a name for it: `expand-images` gives `broker` the studio digest, after the bindings have been checked and for the templates only. A separate `broker` entry in a release's record is refused, and the build script refuses `--name broker`. The mock source is a different image that is never deployed to production: it is not one of these slots (see "The mock source's own image"), production's deployment never reads it, and only `expand-images` for development and test carries one through. `broker-app.bicep` starts it with the broker service's own entry point, `python -m workflow_studio_server.broker.service --host 0.0.0.0 --port 8080`, taken from the module's documented command; the studio container keeps the image's own default command. Both containers run the same qualified digest.

## The mock source's own image

The standalone synthetic pricing source (`Dockerfile.mock-source`, its own `.dockerignore`, target `mock-source`) is a second image, built from its own recipe. It is for development and test and is **not** Studio's artifact, so it is not a slot of `imageSlots` and does not share Studio's script. It is **off**: `buildMockSource` is `false`, and the parameter files' own switch, `shared.deployMockSource`, is `false` too, with no source declared. Turning the pipeline's switch on adds `templates/mock-source-image.yml` to the release job, after Studio's steps:

- **Build and qualify once**, by `scripts/build_mock_source_image.sh`, whose recipe, target and context are fixed in the script and cannot be passed. The default is `docker build --pull=false --target mock-source --iidfile ... -f Dockerfile.mock-source .`. With the parameter `mockSourceWheels` (an approved local wheel folder, validated like the offline cache) it is the recipe's own offline mode: `--network none --platform <target> --build-context mock_source_wheels=<folder> --build-arg MOCK_SOURCE_OFFLINE=1`. The image's platform is read from Docker and must equal the release target's.
- **Qualification.** The script calls `python3 scripts/check_mock_source_image.py --image-id <id>` and writes `mockSource.qualified` only on success. Require the matching digest before promotion.
- **Component list, blocking scan, push by digest, bind, sign.** The same steps as Studio, of the qualified id, in the development build job with the development connection, so the mock lands in **development's registry only**. The push script records the binding with the target `mock-source` (Studio's is `production`), and the checks that follow the build cover both images.
- **Promotion is development to test.** The deployment stages read **`eligibleFile`**, produced by `pipeline_support.py eligible-images`: the release record whole in development and test, and in production with the mock source **omitted**. The image check, the binding check (`--environment`), the signature copy, the signature verification and `expand-images` all read that file, so production copies, verifies and gives its templates exactly Studio's artifact. The check of the record whole comes first, so a malformed entry stops every environment. `check-images` and `expand-images` still refuse the mock if production is ever handed the whole record.
- **Studio and the broker stay one artifact.** `broker` is still not an image of its own and is still given the studio digest for the templates only. The mock must be a different artifact from Studio's: a record that gives both the same digest, or bindings that give both the same local id, is refused.
- **Missing or mismatched bindings fail closed**: an image without a binding, a binding without an image, another digest, another platform, another commit, a target that is not that image's own, or an image not qualified, each stops the release and every deployment, a roll-back included.

**The binding contract** for the integrator: `bindings.json` is `{"format": "studio.image-binding/1", "commit": <full commit>, "images": {NAME: {"imageId": <local sha256 id>, "reference": <repository@sha256:manifest digest>, "platform": <linux/amd64|linux/arm64>, "target": <"production" for studio, "mock-source" for mockSource>, "qualified": true}}}`, one entry per image in `images.json`, made by `push_release_image.sh` only after the qualified marker, and checked by `pipeline_support.py check-bindings` in the release and again in every deployment.

## What a release does

1. **Build and qualify** each promotable image once: the `production` target, then the production-image checker on its local id.
2. **A component list** for each image, and **a scan that blocks** on a high or critical vulnerability that has a fix, for images (by the qualified local id) and for lock files.
3. **Push, bind, sign.** Push by the qualified id, read back the manifest digest, bind the two, and sign the digest. The signer asks the vault to sign; the key is never read. The signature is checked at once against the public half in `signing/`, and the bindings against the images and the commit.
4. **Deploy to development**, with no manual step: refuse a tag; verify each signature; preview and stop on a change outside the group; deploy the jobs; on the very first run only, `rotate-key` makes the key ring; `migrate` runs; deploy the services, `broker` before `studio`; the smoke check as the pipeline's own identity.
5. **Test, then production**, each after a named approval on the Azure DevOps environment: the same, after copying the images and their signatures by digest from development's registry and verifying them in their own.
6. **Packages**, on a release tag only.

**Rolling back** is deploying the previous digests: run with `useImagesFromBuild` set to an earlier build's id. The templates in `deploy/platform` are taken from the commit that build recorded (`commit.txt`), so an image and its infrastructure stay one candidate: a newer template's readiness probe under an older image would report it ready when it is not.

## Release design

1. **Tools.** Image signing with `cosign` against a key in the vault (`azurekms://`); component lists and scans with `trivy`; container builds with `docker`, which the image check already uses. Each is a tool on the agent, not a dependency of the repository, and none is a library. Two are new to the build machine's inventory, so the owner may want to name them. The signer is isolated to two steps of one file, so changing it is one edit. **None has been run, and none of their flags has been checked against current documentation.**
2. **One job for build, scan, push and sign.** The plan's table lists them as separate stages. An image built on one agent is not on the next, and moving images between agents would be a second place for them to be altered.
3. **The key ring needs two phases.** `rotate-key` makes the key ring and `studio` mounts it, so `applications.bicep` takes `phase`: `jobs`, then the jobs run, then `services`. `07 section 6` fixes this order and puts it all in "the third pass".
4. **Copy by `cosign copy`, not the registry's import.** Import may leave the signature behind (07 section 7, "Copying an image between registries"). The tool copies the image and its signature, and the identity behind test's connection needs only pull on development's registry and push on its own. It leaves a tag, `release-<build id>`, in the target registry. Deployments use the digest.
5. **A tag in development's registry too.** The push is `build-<build id>` and the digest is read back. Nothing deploys by tag, and a test refuses one.
6. **Stages are guarded to `main` and release tags**, so a pull request builds nothing for release.
7. **`createKeyRing` is a switch for the first run.** The pipeline's identity cannot read a secret, so it cannot ask whether the key ring exists.

## Verification limits

- **Offline builds** are supported in the documented mode, see "The trusted offline build". `--pull=false` still needs the base images to be on the agent already.
- **One platform, and it is the target's.** The build is a single-platform `docker build`, so its `--iidfile` is one local image's id. A multi-platform build has no single local id and would need the binding reviewed again. See the next section for what is done when the agent and the target differ.
- **The broker's start is wired, and not proved.** `broker-app.bicep` runs `python -m workflow_studio_server.broker.service --host 0.0.0.0 --port 8080`, with `command` and `args` both set so that the image's default is not what runs. Tests tie it to the module's own source and run the module's own argument parser and `build()` locally with synthetic settings. Not proved: that the container platform applies `command` and `args` as assumed, and that the real service starts from the combined image. 7H's local command smoke on that image is the check, and it is pending; nothing here claims a working production service.
- **The broker builds its pricing source from the settings, and none of it is proved hosted.** The service reads `BROKER_SOURCE_PRICING_*`: the contract adapter at an https address, or a synthetic fixture served in-process. It registers that one source and refuses any other name, and it refuses at start a data mark or address the profile does not allow (a live source outside production, the fixture in production, plain http, an address with no adapter). Tests build the service from the settings each environment's parameter file gives, and from the settings development and test will have once the mock is on, with a synthetic mock behind an in-process transport: nothing is called to build it, a read answers marked synthetic, and with no source configured a real read is `unavailable` and fails closed. Not proved: a read of a real source, the source's address in a real network, and the mock source's own deployment, which lane 9A owns and which starts switched off.
- **Production's live source stops the broker at start until a credential provider exists.** `production.json` describes the intended deployment, the contract adapter with live data, and it is correct. This build has no credential provider for the broker's identity or the integration layer's client credentials (06-SPECS.md section 4.6), so it never starts a live source: a broker built from exactly that file stops at start with an error that names the setting and holds no address. No endpoint is called to refuse it, and tests show it, and show that a synthetic source still builds. The service names the missing credential provider and asks the operator to keep the source's actual data mark. In production, relabelling the source synthetic is not a workaround. In production `check-sources` refuses a synthetic source. What lifts the stop is a credential provider, which is the owner's decision (SE-05).
- **Development and test have no source until the mock source is enabled.** The one image that is promoted is the production target, which holds no synthetic corpus, so the fixture cannot run in it: with the fixture declared, the broker stops at start with "this image holds no fixture source". A contract source with no mock to read would be worse, because readiness calls no source: the broker would report ready and fail every read. So `development.json` and `test.json` declare no source, and the broker answers every real read `unavailable`. `pipeline_support.py check-sources` runs before the preview of every applications deployment and refuses the fixture anywhere, a source with no address and no mock deployed, the mock switched on without its image in the release, and live data outside production. The inputs the switch needs, and what development can and cannot claim meanwhile, are in `deploy/platform/HOSTED-PREREQUISITES.md`, "The mock source".
- **The broker's readiness is the ready probe, and it is not proved.** Its liveness is plain `/healthz` and its startup and readiness probes ask `/healthz?probe=ready`. That covers the broker's validated configuration and its constructed adapters. Whether a source can be reached is a question of each call (a source that is down answers `unavailable` after one more attempt, 06-SPECS.md section 4.2 rule 5 and section 4.4), and is never a reason to withhold readiness: the ready probe calls no source, and a test holds both. A broker image from before the service answers the ready probe ignores a query and answers 200, so with it readiness is liveness and says ready for a broker that is not. The pipeline takes `deploy/platform` from the commit the images were built from, so a release's template and image are one candidate, and a roll-back to an older image takes the older template with it. Nothing was run against the real service or a platform probe.
- **The mock source's pipeline is written and switched off.** See "The mock source's own image". Not proved: any of it. What it waits for is 9A's and the integrator's checker of that image, `scripts/check_mock_source_image.py`, and the one real build and its exact qualified digest.

## Operator verification (not proved here)

No registry, signing or hosted agent was used. These are what an operator checks on the first real run, in order, and records. Each is a way the pipeline is wrong rather than unsafe, because each failure stops the run before anything is deployed:

1. On the agent's Docker, `docker image inspect --format '{{.Id}}' <id from --iidfile>` returns that same id. If it does not, the push stops at its tag check. Record which store (classic or containerd) the agent uses.
2. `docker image inspect --format '{{.Os}}/{{.Architecture}}'` of that id gives the platform of the built image, as the build and push checks rely on. With an index digest as the id, confirm it names the single platform and not an empty answer.
3. After the push, `RepoDigests` of the tag holds exactly one digest of the target repository, and the registry's manifest for that digest is the one that was pushed.
4. `cosign sign` of that digest with the vault key, and `cosign verify` of it against the committed public key, succeed.
5. `cosign copy` into test's registry keeps the digest, and `cosign verify` there succeeds on the same digest.
6. `trivy image` accepts a local image id.
7. The offline mode, with the approved build cache, builds and the checker accepts the real image: the combined image proof, still pending.
- **Not proved:** that `trivy image` accepts a local image id, that `cosign sign` of the pushed digest works with the vault key, and that `cosign copy` keeps the manifest digest and signature (the check after a copy verifies the signature in the target registry by that digest, which is as much as can be read). The push step keeps its check by immutable local id: it tags from the qualified id and requires `docker image inspect --format '{{.Id}}'` of the tag to return the same id, which it assumes is how the engine reports it. That is not verified here, and with the containerd image store it is the first thing to look at, because `.Id` and `--iidfile` are two reports of one image. If they differ the push step stops and pushes nothing, so the failure is safe. The platform check also asks `docker image inspect` for the platform of that id, which is the same kind of assumption for an index digest. Both are listed under operator verification below.
- The optional storage stage requires an isolated non-root Linux agent with PostgreSQL 16 tools and OpenSSL 1.1.1 or newer on PATH, uv and the locked Python version. It creates and stops its own TLS-only loopback database with a disposable certificate. Skipped or incomplete contract runs fail.
- Rehearsals through the front door are off, as ID-16 plans: development has no rehearsal applications.
- The smoke check expects HTTP 401 anonymously and HTTP 403 with `application_not_registered` for the unregistered pipeline application on `/api/capabilities`.
- Hosted prerequisites, with the implementation assumptions, are in `deploy/platform/HOSTED-PREREQUISITES.md`.

## Development integration switches

All switches default off. Keep release stages off for a handoff. Pair `developmentSyntheticPricing` in foundation and release inputs for a future approved development pass. The latter sets `buildMockSource`, includes the separate signed mock image and derives the same development file for parameter assembly and source checks. In the administrator pass supply the same derived file from `pipeline_support.py synthetic-profile` for development. This profile accepts only scripted models, the synthetic pricing HTTP contract and an internal mock. Omit any pricing URL. Production omits the mock. Check the broker and mock separately, then request a synthetic record. Readiness alone proves no source call.

The optional `developmentHasRehearsalApplications` step **reads back** two prior decisions for each release through the front door. An independent operator must already have reviewed the synthetic cases for the registered caller. Use a dedicated federated `rehearsalConnection` for that caller, separate from the smoke identity. The check makes six GET requests and cannot submit or approve anything. It establishes result continuity. A complete hosted rehearsal with current human sign-in, authoring and fresh review is a separate check.

Supply `REHEARSAL_EXPECTATIONS_JSON` from the controlled test record. Its two keys are `pricing` and `invoice`. Each has `release_id`, `release_digest`, `approved` and `returned`. Both decisions carry distinct `run_id` values, plus `request_id` and `reference` for pricing or `invoice_id` for invoice. Each approval has `result_sha256`, the lowercase SHA-256 of the independently expected six pricing fields or twelve invoice fields as sorted compact JSON in UTF-8. Use `result_digest` in [the checker](scripts/rehearsal_readback.py). Never generate expectations from the response under test. Reviewers must confirm the exact release and data before using this check.
