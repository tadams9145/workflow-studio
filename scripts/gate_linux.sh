#!/usr/bin/env bash
# Run scripts/gate.sh on Linux from a machine that has a container engine and no Linux agent.
#
#   scripts/gate_linux.sh [--out DIR] [--accepted-record FILE] [--breakage-since REF|unknown]
#                         [gate arguments, such as --port 8789]
#
# Accepted history, against which kept findings may only shrink, is the commit of a
# successful run of this pipeline on the protected branch, named by --accepted-record and
# proved an ancestor of HEAD; with no record, it is the pinned bootstrap commit, which must
# be an ancestor too. Nothing else is accepted, and if neither holds the run stops. A
# reported commit that is not here stops the run as unverifiable. From accepted history to
# HEAD, along first parents, kept findings may only shrink at every step, so a shrink whose
# own run has not finished still binds every later commit.
# GATE_REPOSITORY, GATE_BRANCH and GATE_PIPELINE name the run a record must come from.
#
# The breakage check runs unless --breakage-since names a known commit and nothing in the
# range touches a screen or a rehearsal source at either end, in any of its commits. A range
# that cannot be read, or a detector that fails, stops the run.
#
# Before anything is archived, copied or run: every path of HEAD and of accepted history is
# judged by its name and mode, and their release blobs are read one by one in memory and
# checked for environment values (WK-10). Any failure stops the run here. The inventory is
# left out of every archive by git itself.
#
# The container's console and evidence are held in quarantine. They are published to
# --out/run, and the console shown, only when the gate inside ended normally, its recorded
# exit matches the container's, the copy matches its receipt, the container is proved gone,
# and the evidence is cleared of environment values. Otherwise they are discarded unread.
set -euo pipefail
# The pipeline's job identity belongs to the accepted-history lookup alone. Nothing this
# launcher runs, on this machine or in the container, receives it.
unset SYSTEM_ACCESSTOKEN AZURE_DEVOPS_EXT_PAT

cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT=$PWD
OUT=""
SINCE=""
RECORD=""
GATE_ARGS=()
BREAKAGE_NOT_NEEDED=3
RUN_SECONDS=${GATE_RUN_SECONDS:-9000}
while (($#)); do
  case "$1" in
    --out) OUT=${2:?--out needs a folder}; shift 2 ;;
    --breakage-since) SINCE=${2:?--breakage-since needs a git ref or unknown}; shift 2 ;;
    --accepted-record) RECORD=${2:?--accepted-record needs a file}; shift 2 ;;
    --trusted-ref)
      echo "Stopped: accepted history is not chosen by hand; give --accepted-record." >&2
      exit 2
      ;;
    *) GATE_ARGS+=("$1"); shift ;;
  esac
done

fail() {
  echo "Stopped: $*" >&2
  exit 2
}

HEAD=$(git rev-parse --verify HEAD^{commit}) || fail "HEAD could not be read"
OUT=${OUT:-.demo-tmp/gate-linux/${HEAD:0:12}-$(date -u +%Y%m%dT%H%M%SZ)}
mkdir -p "$(dirname "$OUT")"
OUT=$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")
case "$OUT/" in
  "$ROOT/.demo-tmp/"?*) ;;
  *) fail "give --out a new folder under $ROOT/.demo-tmp/" ;;
esac
[[ -e $OUT ]] && fail "$OUT already exists; give a new folder"
mkdir -p "$OUT"
if [[ -n $(git status --porcelain --untracked-files=no) ]]; then
  echo "Note: uncommitted changes are not gated; the gate runs on $HEAD." >&2
fi

IMAGE=studio-gate-toolchain:local
NAME=studio-gate-$$
STARTED=0
WORK=$(mktemp -d "$ROOT/.demo-tmp/gate-linux-work.XXXXXX")

# A finite limit for one command, on any platform.
bounded() {
  local seconds=$1
  shift
  python3 -c '
import subprocess, sys
try:
    sys.exit(subprocess.run(sys.argv[2:], timeout=float(sys.argv[1])).returncode)
except subprocess.TimeoutExpired:
    print(f"Stopped after {sys.argv[1]} seconds: {sys.argv[2]}", file=sys.stderr)
    sys.exit(124)
' "$seconds" "$@"
}

# Remove this run's container and prove it gone. A listing that fails proves nothing.
remove_container() {
  local listed
  bounded 120 docker rm -f "$NAME" >/dev/null 2>&1 || true
  if ! listed=$(bounded 60 docker ps -a -q --filter "name=^/${NAME}$" 2>/dev/null); then
    echo "The removal of the container $NAME could not be verified." >&2
    return 1
  fi
  if [[ -n $listed ]]; then
    echo "The container $NAME could not be removed." >&2
    return 1
  fi
}

cleanup() {
  if ((STARTED)); then remove_container || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM

# --- Accepted history -------------------------------------------------------------------------
record_args=()
[[ -n $RECORD ]] && record_args=(--record "$RECORD")
if [[ -z $RECORD && ${GATE_REQUIRE_RECORD:-0} == 1 ]]; then
  fail "a record of the last successful run is required here, fetched by this run"
fi
chosen=0
accepted=$(python3 scripts/gate_support.py accepted --head "$HEAD" \
  ${record_args[@]+"${record_args[@]}"} --repository "${GATE_REPOSITORY:-studio}" \
  --branch "${GATE_BRANCH:-refs/heads/main}" --pipeline "${GATE_PIPELINE:-gate}") || chosen=$?
if ((chosen == 5)); then
  echo "$accepted"
  fail "accepted history cannot be verified here"
elif ((chosen)); then
  echo "$accepted"
  fail "no accepted history could be proved"
fi
TRUSTED=${accepted%% *}
echo "Accepted history: $TRUSTED (${accepted#* })"

# --- Both trees, by name, then by value, before anything is archived ------------------------------
for tree in "$HEAD" "$TRUSTED"; do
  python3 scripts/gate_support.py tree-check --tree "$tree" || fail "a path in ${tree:0:12} is refused"
done
specs=$(python3 scripts/gate_support.py restricted-pathspecs) ||
  fail "the restricted paths could not be listed"
[[ -n $specs ]] || fail "the restricted paths could not be listed"
EXCLUDES=()
while IFS= read -r spec; do EXCLUDES+=("$spec"); done <<<"$specs"
for tree in "$HEAD" "$TRUSTED"; do
  python3 scripts/gate_support.py tree-values --tree "$tree" --reference "$ROOT" ||
    fail "the release files of ${tree:0:12} hold an environment value, or could not be checked"
done
# Only once both trees are clear: kept findings may only shrink at every first-parent step.
python3 scripts/gate_support.py baseline-chain --accepted "$TRUSTED" --head "$HEAD" ||
  fail "kept findings grew along history since ${TRUSTED:0:12}"

# --- The change range and the breakage check ------------------------------------------------
if [[ -z $SINCE || "$SINCE" == unknown ]]; then
  echo "No known start for the change range: the range is unknown, so the breakage check runs."
  GATE_ARGS+=(--breakage)
else
  git rev-parse --verify --quiet "$SINCE^{commit}" >/dev/null ||
    fail "the change range could not be read from $SINCE"
  detected=0
  python3 scripts/gate_support.py needs-breakage --base "$SINCE" --head "$HEAD" || detected=$?
  if ((detected == 0)); then
    GATE_ARGS+=(--breakage)
  elif ((detected == BREAKAGE_NOT_NEEDED)); then
    echo "No screen or rehearsal changed since $SINCE; the breakage check is not required."
  else
    fail "the breakage detector failed ($detected)"
  fi
fi

# --- Archives of what was just checked ---------------------------------------------------------
git archive --format=tar "$HEAD" -- . "${EXCLUDES[@]}" |
  python3 scripts/gate_support.py filter-archive >"$WORK/source.tar" ||
  fail "the sources could not be archived"
git archive --format=tar "$TRUSTED" -- . "${EXCLUDES[@]}" |
  python3 scripts/gate_support.py filter-archive >"$WORK/trusted.tar" ||
  fail "accepted history could not be archived"

# Bind the exported files to the exact tree above. No Git database crosses the boundary.
python3 scripts/gate_sources.py "$HEAD" "$WORK/inputs" "$ROOT/.demo-tmp/cache-linux" ||
  fail "the qualification sources could not be prepared"

mkdir "$WORK/out"
echo "Building $IMAGE from scripts/gate_toolchain.Dockerfile"
EMPTY=$(mktemp -d)
build=0
bounded 1800 docker build --pull=false --iidfile "$WORK/inputs/toolchain.iid" \
  -t "$IMAGE" -f scripts/gate_toolchain.Dockerfile "$EMPTY" \
  >"$WORK/out/toolchain-build.log" 2>&1 || build=$?
rmdir "$EMPTY"
if ((build)); then
  python3 scripts/gate_support.py receipt --directory "$WORK/out"
  python3 scripts/gate_support.py publish-cleared --quarantine "$WORK/out" --out "$OUT/run" \
    --root "$ROOT" >/dev/null || true
  fail "the toolchain image did not build; its log is in $OUT/run only if it was cleared"
fi
# A concurrent gate may retag the toolchain. Use only this build's immutable ID,
# also mounted read-only for the installed Q01 and invoice receipts.
IMAGE_ID=$(python3 scripts/gate_sources.py --image-id "$WORK/inputs") ||
  fail "the built toolchain image could not be identified"
echo "$HEAD" >"$OUT/head.txt"
echo "$TRUSTED" >"$OUT/accepted.txt"

# Only a release-enabled tag produces an internal package handoff, never a branch or PR.
PACKAGE_COMMIT=""
if [[ ${BRANCH:-} == refs/tags/v* && ${RELEASE_PACKAGES:-} == [Tt]rue ]]; then
  PACKAGE_COMMIT=$HEAD
fi
echo "Gating ${HEAD:0:12} in $NAME"
STARTED=1
run=0
bounded "$RUN_SECONDS" docker run --rm --pull=never -i --name "$NAME" \
  -v "$ROOT/.demo-tmp/cache-linux:/cache" -v "$WORK/out:/out" \
  -v "$WORK/trusted.tar:/trusted.tar:ro" -v "$WORK/inputs:/gate-inputs:ro" \
  --user "$(id -u):$(id -g)" -e HOME=/tmp/home \
  -e GATE_PACKAGE_COMMIT="$PACKAGE_COMMIT" \
  -e GATE_CACHE=/cache -e GATE_QUARANTINED=1 -e GATE_VALUES_CHECKED=1 \
  "$IMAGE_ID" bash -c '
    set -uo pipefail
    mkdir -p "$HOME" /tmp/repo /tmp/trusted || exit 70
    tar -xf - -C /tmp/repo && tar -xf /trusted.tar -C /tmp/trusted || exit 70
    cd /tmp/repo
    status=0
    scripts/gate.sh --out .demo-tmp/gate --trusted /tmp/trusted "$@" >/out/console.log 2>&1 ||
      status=$?
    mkdir -p /out/gate || exit 71
    tar --exclude=./store-mac.key --exclude=./wheelhouse --exclude=./sdk \
      --exclude=./client-dist --exclude=./scan-tree -C .demo-tmp/gate -cf - . |
      tar -xf - -C /out/gate || exit 71
    # The same receipt and clearance as all other evidence. No build inputs, caches
    # or keys travel. A failed gate never exports a package candidate.
    if [[ $status == 0 && -n $GATE_PACKAGE_COMMIT ]]; then
      mkdir /out/packages || exit 71
      cp .demo-tmp/gate/sdk/{*.whl,*.tgz,SHA256SUMS,qualification.json} /out/packages/ || exit 71
      echo "$GATE_PACKAGE_COMMIT" >/out/commit.txt || exit 71
    fi
    echo "$status" >/out/gate-exit || exit 71
    python3 scripts/gate_support.py receipt --directory /out || exit 72
    exit "$status"
  ' gate ${GATE_ARGS[@]+"${GATE_ARGS[@]}"} <"$WORK/source.tar" >/dev/null 2>&1 || run=$?

# --- Only a normal, verified run is published ---------------------------------------------------
removed=1
remove_container || removed=0
STARTED=0
reason=""
if ((removed == 0)); then
  reason="the container could not be proved gone"
elif ((run >= 70)); then
  case $run in
    70) reason="the sources could not be unpacked in the container" ;;
    71 | 72) reason="the evidence copy or its receipt failed" ;;
    124) reason="the gate did not finish in time" ;;
    *) reason="the container ended abnormally ($run)" ;;
  esac
fi
if [[ -n $reason ]]; then
  rm -rf "$WORK/out"
  echo "Nothing is published or shown: $reason."
  exit 1
fi
if ! python3 scripts/gate_support.py publish-cleared --quarantine "$WORK/out" --out "$OUT/run" \
  --root "$ROOT" --expect-exit "$run"; then
  echo "Nothing is shown: the run's output was not certified."
  exit 1
fi
cat "$OUT/run/console.log"
exit "$run"
