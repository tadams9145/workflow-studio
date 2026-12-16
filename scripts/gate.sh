#!/usr/bin/env bash
# The whole gate, in one script (WK-02, WK-04; 08-SECURITY-AND-TESTS.md section 2).
#
#   scripts/gate.sh --trusted DIR [--out DIR] [--port N] [--walk-port N] [--breakage]
#
# It is written for Linux, and runs wherever the toolchain in 10-RULES.md section 5 is on
# the PATH: Python at the version in .python-version (uv never downloads one), uv, Node 24,
# a Chrome or Chromium named by STUDIO_BROWSER_EXECUTABLE, and gitleaks. It downloads no
# browser. Every part writes its own log under --out, a new folder under .demo-tmp/. A part
# that fails prints the end of its log; the gate then carries on with the parts that do not
# depend on it, and exits 1 at the end with each failure named. --breakage adds the breakage
# check, which is required whenever a screen or a rehearsal changed. --trusted names a tree
# of accepted history, against which kept findings may only shrink.
#
# No diagnostic is shown before it is cleared of environment values (WK-10). Run in place,
# the gate clears a log against the inventory before printing its end. Under
# scripts/gate_linux.sh (GATE_QUARANTINED=1) the console and the evidence stay in quarantine
# until the launcher has cleared them.
set -euo pipefail
# No pipeline job identity reaches anything the gate runs.
unset SYSTEM_ACCESSTOKEN AZURE_DEVOPS_EXT_PAT

cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT=$PWD
PORT=8787
WALK_PORT=8795
OUT=""
BREAKAGE=0
TRUSTED=""

usage() {
  sed -n '2,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit "${1:-2}"
}

while (($#)); do
  case "$1" in
    --out) OUT=${2:?--out needs a folder}; shift 2 ;;
    --port) PORT=${2:?--port needs a number}; shift 2 ;;
    --walk-port) WALK_PORT=${2:?--walk-port needs a number}; shift 2 ;;
    --breakage) BREAKAGE=1; shift ;;
    --trusted) TRUSTED=${2:?--trusted needs a folder}; shift 2 ;;
    -h | --help) usage 0 ;;
    *) echo "Unknown argument: $1" >&2; usage ;;
  esac
done

# Each of the 18 browser files, and what it is. The gate refuses to run if a file under
# studio-ui/tests/ matching *.browser.mjs is missing here, or named here and missing there.
# The Access keyboard check starts a local fixture. The other 13 run standalone with node.
BROWSER_CHECKS=(access-keyboard access-token certified-type local-sign-in pricing-canvas pricing-history-reads
  pricing-history pricing-hosted-identity pricing-request release-suspension
  review-packet-preview review-status rule-approval uncertified-authoring)
# The two rehearsals' screen parts, started by their Python drivers.
BROWSER_REHEARSALS=(pricing-rehearsal type-rehearsal)
# The six-role walk-through, started by its Python driver.
BROWSER_WALKTHROUGH=(demo-walkthrough)
# The breakage check, which reruns the type rehearsal against declared breaks.
BROWSER_BREAKAGE=(type-rehearsal-breakage)

export UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
export PYTHONUNBUFFERED=1 NO_COLOR=1
CACHE=${GATE_CACHE:-$ROOT/.demo-tmp/cache}
export UV_CACHE_DIR=${UV_CACHE_DIR:-$CACHE/uv}
export npm_config_cache=${npm_config_cache:-$CACHE/npm}
unset VIRTUAL_ENV PYTHONPATH STUDIO_PARTS
# A Studio given a database needs exactly one key source; the gate uses a file of its own.
unset STUDIO_STORE_MAC_KEY STUDIO_STORE_MAC_KEY_FILE

OUT=${OUT:-.demo-tmp/gate/$(date -u +%Y%m%dT%H%M%SZ)}
mkdir -p "$(dirname "$OUT")"
OUT=$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")
case "$OUT/" in
  "$ROOT/.demo-tmp/"?*) ;;
  *) echo "Give --out a new folder under $ROOT/.demo-tmp/." >&2; exit 2 ;;
esac
if [[ -e $OUT ]]; then
  echo "$OUT already exists. Give a new folder." >&2
  exit 2
fi
mkdir -p "$OUT"
PY=$ROOT/.venv/bin/python
SUMMARY=$OUT/summary.tsv
MANIFEST=$OUT/release-manifest
printf 'part\texit\tseconds\n' >"$SUMMARY"
FAILED=()
ABORTED=""

# Run one part with its output in its own log. errexit does not reach inside a part, so
# each function below returns its own failure.
step() {
  local name=$1 status=0 started=$SECONDS
  shift
  echo "-- $name"
  "$@" >"$OUT/$name.log" 2>&1 || status=$?
  printf '%s\t%s\t%s\n' "$name" "$status" "$((SECONDS - started))" >>"$SUMMARY"
  if ((status)); then
    FAILED+=("$name")
    echo "   FAILED ($status) after $((SECONDS - started)) s"
    show_cleared "$OUT/$name.log"
  else
    echo "   passed in $((SECONDS - started)) s"
  fi
  return "$status"
}

# The end of a failed part's log, once it is cleared. In quarantine the launcher clears the
# whole console before anyone sees it; in place, the log is cleared here first.
show_cleared() {
  local log=$1 python=$PY check
  [[ -x $python ]] || python=python3
  if [[ ${GATE_QUARANTINED:-0} != 1 ]]; then
    # Shown only if the copy and its clearance both succeed.
    if ! check=$(mktemp -d) || ! cp "$log" "$check/" ||
      ! "$python" scripts/gate_support.py evidence-check --evidence "$check" >/dev/null 2>&1; then
      [[ -n ${check:-} ]] && rm -rf "$check"
      echo "   The end of $(basename "$log") is withheld until cleared."
      return 0
    fi
    rm -rf "$check"
  fi
  echo "   The end of $(basename "$log"):"
  tail -n 30 "$log" | sed 's/^/   | /'
}

# A part the later parts depend on: if it fails, stop and say so.
need() {
  step "$@" || {
    ABORTED=$1
    finish
  }
}

# A finite limit for one command, where the platform has timeout(1), as Linux agents do.
limited() {
  local seconds=$1
  shift
  if command -v timeout >/dev/null; then
    timeout --kill-after=30 "$seconds" "$@"
  else
    "$@"
  fi
}

finish() {
  # Every run, finished or stopped, ends with the evidence boundary. If the evidence cannot
  # be cleared, nothing more of it is shown: no summary, no counts.
  if ! step evidence-boundary evidence_boundary; then
    echo
    echo "The evidence was not cleared; the summary, counts and logs are withheld."
    exit 1
  fi
  echo
  echo "Gate summary ($OUT):"
  column -t -s $'\t' "$SUMMARY" 2>/dev/null || cat "$SUMMARY"
  local counted
  for counted in "$OUT"/*.counts; do
    if [[ -e $counted ]]; then sed 's/^/  /' "$counted"; fi
  done
  if [[ -n $ABORTED ]]; then
    echo "Stopped: $ABORTED failed, and the parts after it need it."
  fi
  if ((${#FAILED[@]})); then
    echo "FAILED: ${FAILED[*]}"
    exit 1
  fi
  echo "PASSED"
  exit 0
}

# --- Toolchain --------------------------------------------------------------------------
toolchain() {
  local problems=0 tool
  for tool in uv node npm diff cmp tar gitleaks; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool"; problems=1; }
  done
  if command -v node >/dev/null &&
    [[ $(node -p 'process.versions.node.split(".")[0]') != 24 ]]; then
    echo "Node 24 is required; found $(node --version)"
    problems=1
  fi
  if [[ -z ${STUDIO_BROWSER_EXECUTABLE:-} || ! -x ${STUDIO_BROWSER_EXECUTABLE:-} ]]; then
    echo "Set STUDIO_BROWSER_EXECUTABLE to an installed Chrome or Chromium; none is downloaded."
    problems=1
  fi
  echo "Python $(cat .python-version) from .python-version, with downloads off"
  if command -v uv >/dev/null; then uv --version; fi
  if command -v node >/dev/null; then echo "Node $(node --version)"; fi
  if command -v gitleaks >/dev/null; then echo "gitleaks $(gitleaks version)"; fi
  if ((problems == 0)); then "$STUDIO_BROWSER_EXECUTABLE" --version || problems=1; fi
  uname -srm
  return "$problems"
}

browser_files() {
  "$PY" scripts/gate_support.py browser-files --checks "${BROWSER_CHECKS[@]}" \
    --rehearsals "${BROWSER_REHEARSALS[@]}" --walkthrough "${BROWSER_WALKTHROUGH[@]}" \
    --breakage "${BROWSER_BREAKAGE[@]}"
}

# --- Secret scan ------------------------------------------------------------------------
# The release manifest: tracked files when git is there; otherwise, in a fresh export of
# HEAD, every file but what the gate and its tools make. Staging reads only the manifest's
# regular files inside the checkout: restricted paths are left out (WK-10), and a credential
# file name or a link leaving the checkout fails before anything is read. Only each
# finding's rule, file and line are kept.
release_manifest() {
  if [[ -e .git ]] && command -v git >/dev/null; then
    git ls-files -z --cached
  else
    find . -type f ! -path './.git/*' ! -path './.demo-tmp/*' ! -path './.venv/*' \
      ! -path '*/node_modules/*' ! -path '*/__pycache__/*' ! -path './.*_cache/*' \
      ! -path './studio-ui/dist/*' -print0
  fi
}

secret_scan() {
  local tree=$OUT/scan-tree raw status=0 config=()
  raw=$(mktemp -d)
  release_manifest >"$MANIFEST" || return 1
  "$PY" scripts/gate_support.py stage --destination "$tree" <"$MANIFEST" || return 1
  if [[ -f .gitleaks.toml ]]; then config=(--config "$ROOT/.gitleaks.toml"); fi
  limited 900 gitleaks dir "$tree" ${config[@]+"${config[@]}"} --redact --no-banner --exit-code 1 \
    --report-format json --report-path "$raw/report.json" || status=$?
  if [[ -f $raw/report.json ]]; then
    "$PY" scripts/gate_support.py scan-metadata --report "$raw/report.json" --prefix "$tree" \
      --out "$OUT/secret-scan-findings.json" || status=1
  fi
  rm -rf "$tree" "$raw"
  return "$status"
}

# Environment values outside the inventory, found by value and class, apart from the secret
# scan (WK-10). A finding is a stop for the owner. Under the launcher the release files were
# checked on the host before the run, where the inventory is; here it is absent.
environment_values() {
  local status=0
  [[ -s $MANIFEST ]] || release_manifest >"$MANIFEST"
  # Before the environment is synced: the check needs nothing but the standard library.
  python3 scripts/gate_support.py release-values --manifest "$MANIFEST" || status=$?
  if ((status == 4)) && [[ ${GATE_VALUES_CHECKED:-0} == 1 ]]; then
    echo "The launcher checked the release files on the host before the run."
    return 0
  fi
  return "$status"
}

# No evidence the gate keeps may hold an environment value. Under the launcher the whole
# quarantine is cleared on the host; in place, here. Paths and classes only are printed.
evidence_boundary() {
  local python=$PY
  [[ -x $python ]] || python=python3
  if [[ ${GATE_QUARANTINED:-0} == 1 ]]; then
    echo "The launcher clears the quarantined evidence on the host."
    return 0
  fi
  "$python" scripts/gate_support.py evidence-check --evidence "$OUT" --remove
}

# Kept findings may only shrink against accepted history. Where accepted history has a
# baseline, the candidate's may not exceed it, file by file and rule; where it has none, the
# first baseline may not exceed the findings measured on accepted history itself.
baseline_trust() {
  local status=0 work
  if [[ -z $TRUSTED || ! -d $TRUSTED ]]; then
    echo "Give --trusted <a tree of accepted history>; the baseline is not trusted without it."
    return 2
  fi
  if [[ -f $TRUSTED/scripts/gate_baseline.json ]]; then
    "$PY" scripts/gate_support.py baseline-trust --trusted "$TRUSTED"
    return
  fi
  work=$(mktemp -d)
  (
    cd "$TRUSTED" || exit 2
    "$ROOT/.venv/bin/ruff" check --no-cache --output-format json >"$work/lint.json" ||
      (($? <= 1)) || exit 2
    "$ROOT/.venv/bin/ruff" format --no-cache --check --output-format concise \
      >"$work/format.txt" 2>&1 || (($? <= 1)) || exit 2
    # Accepted history without a baseline predates lane 7A, so its folders have their old names.
    "$PY" -m mypy --config-file "$ROOT/pyproject.toml" --cache-dir "$work/mypy-cache" \
      src qualification studio_lab packages/eva-workflow-sdk/src/eva_workflow_sdk \
      >"$work/mypy.txt" 2>&1 || (($? <= 1)) || exit 2
  ) || status=$?
  if ((status == 0)); then
    "$PY" scripts/gate_support.py baseline-trust --trusted "$TRUSTED" --lint "$work/lint.json" \
      --format "$work/format.txt" --mypy "$work/mypy.txt" || status=$?
  else
    echo "The findings of accepted history could not be measured."
  fi
  rm -rf "$work"
  return "$status"
}

# --- Kept findings, by file and rule ----------------------------------------------------
typecheck() {
  local status=0
  limited 900 "$PY" -m mypy >"$OUT/mypy.txt" 2>&1 || status=$?
  if ((status > 1)); then cat "$OUT/mypy.txt"; return "$status"; fi
  "$PY" scripts/gate_support.py baseline mypy --findings "$OUT/mypy.txt"
}

lint() {
  local status=0
  limited 300 .venv/bin/ruff check --output-format json >"$OUT/ruff.json" || status=$?
  if ((status > 1)); then return "$status"; fi
  "$PY" scripts/gate_support.py baseline ruff-lint --findings "$OUT/ruff.json"
}

format_check() {
  local status=0
  limited 300 .venv/bin/ruff format --check --output-format concise >"$OUT/ruff-format.txt" \
    2>&1 || status=$?
  if ((status > 1)); then cat "$OUT/ruff-format.txt"; return "$status"; fi
  "$PY" scripts/gate_support.py baseline ruff-format --findings "$OUT/ruff-format.txt"
}

# --- Counted test runs ------------------------------------------------------------------
counted_tap() {
  local name=$1 status=0
  shift
  limited 900 node --test --test-reporter=tap "$@" >"$OUT/$name.tap" 2>&1 || status=$?
  "$PY" scripts/gate_support.py counts "$name" tap "$OUT/$name.tap" | tee "$OUT/$name.counts" ||
    status=1
  return "$status"
}

python_tests() {
  local status=0
  limited 3600 "$PY" -m pytest -q -rs --junitxml="$OUT/pytest.xml" || status=$?
  "$PY" scripts/gate_support.py counts pytest junit "$OUT/pytest.xml" |
    tee "$OUT/pytest.counts" || status=1
  return "$status"
}

# --- Generated files --------------------------------------------------------------------
# Every generated file is built afresh in memory and compared with what is committed: the
# seven example bundles and the six starter files. Nothing is written.
client_drift() {
  diff -rq packages/workflow-studio-client/dist "$OUT/client-dist"
}

wheelhouse() {
  uv export --offline --frozen --package workflow-studio-server --no-dev --no-emit-workspace \
    --output-file "$OUT/third-party-requirements.txt" || return 1
  limited 1800 "$PY" scripts/gate_support.py wheelhouse \
    --export "$OUT/third-party-requirements.txt" --out "$WHEELS" --cache "$CACHE/wheels"
}

# The seed and the walk-through read the key itself, not a file, and must share it. It is
# put in their environment only, from the gate's key file, and never printed.
with_key_value() {
  local seconds=$1
  shift
  STUDIO_STORE_MAC_KEY=$(<"$KEY") limited "$seconds" "$@"
}

# --- The run ----------------------------------------------------------------------------
echo "Gate on $(uname -s), output in $OUT"
need toolchain toolchain
# The sources are checked for environment values, by name and content, before anything is
# synced, built or staged. Each of the next parts stops the gate if it fails.
need environment-values environment_values
need sync limited 1800 uv sync --frozen --group dev
need browser-files browser_files
need dependency-check limited 120 "$PY" scripts/security/check_local_dependencies.py
need secret-scan secret_scan

# The key for parts that need a database: a regular file, hex, never printed or committed.
KEY=$OUT/store-mac.key
(umask 077 && "$PY" -c 'import secrets; print(secrets.token_hex(32))' >"$KEY")
KEYED=(env "STUDIO_STORE_MAC_KEY_FILE=$KEY")
export STUDIO_FIXTURE_PYTHON=$PY
SDK=$OUT/sdk
WHEELS=$OUT/wheelhouse

# What the tests need and no command list records, built first.
need npm-ci limited 900 bash -c 'cd studio-ui && npm ci --ignore-scripts --no-audit --no-fund'
need ui-build limited 900 bash -c 'cd studio-ui && npm run build'
need client-compile limited 300 studio-ui/node_modules/.bin/tsc -p packages/workflow-studio-client \
  --noEmitOnError --outDir "$OUT/client-dist"
step client-drift client_drift || true
need api-docs limited 300 "${KEYED[@]}" "$PY" scripts/build_api_docs.py \
  --output studio-ui/dist/api-docs
need guides limited 300 "$PY" scripts/build_guides.py --output studio-ui/dist/guides
SDK_ARGS=(--output "$SDK" --compiled-client "$OUT/client-dist")
if [[ -n ${GATE_PACKAGE_COMMIT:-} ]]; then SDK_ARGS+=(--release); fi
need sdk limited 600 "${KEYED[@]}" "$PY" scripts/build_sdk.py --ui-directory studio-ui/dist \
  "${SDK_ARGS[@]}"
need wheelhouse wheelhouse
if [[ -n ${GATE_PACKAGE_COMMIT:-} ]]; then
  need installed-packages limited 600 "$PY" -m scripts.check_sdk_packages \
    --artifacts "$SDK" --wheelhouse "$WHEELS"
fi

# The local installed exercises use the same archives and locked wheels on every build.
# Only the Linux launcher's read-only inputs can stand in for a real checkout.
QUALIFY=(env -u GATE_INPUTS)
if [[ ! -e .git && ${GATE_QUARANTINED:-0} == 1 ]]; then
  QUALIFY+=(GATE_INPUTS=/gate-inputs)
fi
PACKAGES=(--artifacts "$SDK" --wheelhouse "$WHEELS")
step q01 limited 2400 "${QUALIFY[@]}" "$PY" scripts/q01_acceptance.py "${PACKAGES[@]}" \
  --output "$OUT/q01.json" || true
step invoice-workers limited 1200 "${QUALIFY[@]}" "$PY" scripts/qualify_invoice_workers.py \
  "${PACKAGES[@]}" --output "$OUT/invoice-workers.json" || true
step seeded-guide limited 900 "$PY" -m scripts.qualify_seeded_guide "${PACKAGES[@]}" \
  --port "$PORT" --output "$OUT/seeded-guide.json" || true
step studio-upgrade limited 1200 "${QUALIFY[@]}" "$PY" scripts/qualify_studio_upgrade.py || true

# Python, types, lint and format.
step pytest python_tests || true
step mypy typecheck || true
step ruff-lint lint || true
step ruff-format format_check || true
step baseline-trust baseline_trust || true
# The gate's own entry scripts, run for real against fake tools: a suite of its own.
step gate-selftest limited 1200 "$PY" scripts/gate_selftest.py || true

# The interface and the client.
step ui-tests counted_tap ui-tests studio-ui/tests/*.test.mjs || true
step client-tests counted_tap client-tests packages/workflow-studio-client/*.test.mjs || true

# Generated files: each is regenerated or checked, and a difference fails.
step type-list limited 300 "$PY" scripts/build_certified_types.py --check || true
step type-parity limited 600 "$PY" scripts/build_type_parity.py --check || true
step generated-files limited 600 "$PY" scripts/gate_support.py generated || true
step api-docs-check limited 300 "${KEYED[@]}" "$PY" scripts/build_api_docs.py \
  --output studio-ui/dist/api-docs --check || true
step guides-check limited 300 "$PY" scripts/build_guides.py \
  --output studio-ui/dist/guides --check || true

# The 14 browser checks.
for name in "${BROWSER_CHECKS[@]}"; do
  if [[ $name == access-keyboard ]]; then
    step "browser-$name" limited 2400 "$PY" scripts/access_keyboard_browser_check.py --port "$PORT" || true
  else
    step "browser-$name" limited 2400 node "studio-ui/tests/$name.browser.mjs" || true
  fi
done

# Both rehearsals: pricing, and the type rehearsal for every type that reserves no workflow ID.
ARTIFACTS=(--artifacts "$SDK" --wheelhouse "$WHEELS" --port "$PORT")
step pricing-rehearsal limited 1200 "$PY" scripts/pricing_demo_rehearsal.py "${ARTIFACTS[@]}" \
  --evidence "$OUT/pricing" || true
need rehearsal-types "$PY" scripts/gate_support.py rehearsal-types
mapfile -t TYPES <"$OUT/rehearsal-types.log"
for type in "${TYPES[@]}"; do
  step "type-rehearsal-$type" limited 1800 "$PY" scripts/type_demo_rehearsal.py --type "$type" \
    "${ARTIFACTS[@]}" --evidence "$OUT/type-$type" || true
done

# Pricing review version 2 runs its own 43-case check and its installed SDK and browser rehearsal.
step pricing-v2-cases limited 900 "$PY" scripts/pricing_v2_cases.py || true
step pricing-v2-journey limited 900 "$PY" scripts/pricing_v2_journey.py --freshness "${ARTIFACTS[@]}" \
  --evidence "$OUT/pricing-v2" || true
# The same journey with token sign-in: locally signed synthetic identities and broker.
step pricing-v2-token-journey limited 900 "$PY" scripts/pricing_v2_token_journey.py --port "$PORT" \
  --evidence "$OUT/pricing-v2-token" || true

# The six-role walk-through, on a seeded synthetic workspace.
step walk-seed with_key_value 300 "$PY" scripts/seed_demo_workspace.py \
  --database "$OUT/walk.sqlite" || true
step walkthrough with_key_value 1800 "$PY" scripts/demo_walkthrough.py \
  --database "$OUT/walk.sqlite" --port "$WALK_PORT" --evidence "$OUT/walk" || true

if ((BREAKAGE)); then
  for type in "${TYPES[@]}"; do
    step "breakage-$type" limited 4200 "$PY" scripts/type_rehearsal_breakage_check.py \
      --type "$type" "${ARTIFACTS[@]}" --evidence "$OUT/breakage-$type" || true
  done
fi

finish
