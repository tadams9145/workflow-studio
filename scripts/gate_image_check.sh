#!/usr/bin/env bash
# Build the studio image, start it, and check it (07-INFRASTRUCTURE.md section 10).
#
#   scripts/gate_image_check.sh [--port N] [--tag NAME] [--out DIR]
#
# Checks: the health route answers 200; an anonymous API call is refused with 401; the
# screens' files reachable from index.html and all five API reference files are in the image;
# every file of the SDK's source package, its Python and its data alike, is in the image as
# the source holds it; and the image holds no restricted path (WK-10), looked for by name.
#
# The container listens on 127.0.0.1 only, uses a throwaway store with a key of its own and
# synthetic placeholders for its public address. Every probe is bounded. Every container the
# script makes is removed, and its removal checked, whether the checks pass or not. The logs
# are held in quarantine and published to --out only once cleared of environment values;
# nothing from them is shown before.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT=$PWD
PORT=8787
TAG=studio-image-check:local
OUT=""
while (($#)); do
  case "$1" in
    --port) PORT=${2:?--port needs a number}; shift 2 ;;
    --tag) TAG=${2:?--tag needs a name}; shift 2 ;;
    --out) OUT=${2:?--out needs a folder}; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done
OUT=${OUT:-.demo-tmp/image-check/$(date -u +%Y%m%dT%H%M%SZ)}
if [[ -e $OUT ]]; then
  echo "$OUT already exists. Give a new folder." >&2
  exit 2
fi
mkdir -p "$ROOT/.demo-tmp"
WORK=$(mktemp -d "$ROOT/.demo-tmp/image-check-work.XXXXXX")
Q=$WORK/quarantine
mkdir -p "$Q"
NAME=studio-image-check-$$
FILES=$NAME-files
HOST=studio.example.invalid
ORIGIN=http://127.0.0.1:$PORT
RUNNER=""
failures=()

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

# Remove each container this script made, by its exact name, and prove it gone. A listing
# that fails, or times out, proves nothing, so it is a failure. Other containers are not
# touched.
remove_containers() {
  local name problem=0 listed
  for name in "$NAME" "$FILES"; do
    bounded 120 docker rm -f "$name" >/dev/null 2>&1 || true
    if ! listed=$(bounded 60 docker ps -a -q --filter "name=^/${name}$" 2>/dev/null); then
      echo "The removal of the container $name could not be verified." >&2
      problem=1
    elif [[ -n $listed ]]; then
      echo "The container $name could not be removed." >&2
      problem=1
    fi
  done
  if [[ -n $RUNNER ]]; then
    kill "$RUNNER" 2>/dev/null || true
    wait "$RUNNER" 2>/dev/null || true
    RUNNER=""
  fi
  return "$problem"
}

cleanup() {
  remove_containers || true
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM

# One bounded request. Prints curl's exit and the HTTP status together, as "EXIT STATUS": a
# status counts only with exit 0, which means the whole response arrived.
probe() { # curl's own arguments
  local code exit=0
  code=$(curl -s --connect-timeout 2 --max-time 5 -H "Host: $HOST" -w '%{http_code}' "$@") ||
    exit=$?
  echo "$exit ${code:-000}"
}

# Whether a probe failed only because the server is not yet accepting connections.
not_ready() { # "EXIT STATUS"
  case ${1%% *} in
    7 | 28 | 52 | 56) return 0 ;;
    *) return 1 ;;
  esac
}

# Ask until a complete answer arrives, retrying only while the server is not ready.
ask() { # tries, then curl's own arguments
  local tries=$1 answer
  shift
  for _ in $(seq 1 "$tries"); do
    answer=$(probe "$@")
    not_ready "$answer" || break
    if [[ -n $RUNNER ]] && ! kill -0 "$RUNNER" 2>/dev/null; then break; fi
    sleep 1
  done
  echo "$answer"
}

echo "-- build $TAG"
if ! bounded 1800 docker build --pull=false -t "$TAG" -f Dockerfile . >"$Q/build.log" 2>&1; then
  failures+=("the image did not build; its log is published only once cleared")
fi

if ((${#failures[@]} == 0)); then
  # The container runs as this script's own job and is removed by remove_containers.
  echo "-- start on 127.0.0.1:$PORT"
  docker run --rm --name "$NAME" -p "127.0.0.1:$PORT:8080" \
    -e STUDIO_DATABASE= \
    -e STUDIO_PUBLIC_BASE_URL="https://$HOST" \
    -e STUDIO_ALLOWED_HOSTS="$HOST" \
    "$TAG" >"$Q/container.log" 2>&1 &
  RUNNER=$!

  health=$(ask 60 -o /dev/null "$ORIGIN/healthz")
  if [[ $health == "0 200" ]]; then
    echo "   health: a complete 200"
  else
    failures+=("health answered '$health' (curl exit, HTTP status), not a complete 200")
  fi

  refusal=$(ask 5 -o "$Q/anonymous.json" "$ORIGIN/api/capabilities")
  if [[ $refusal == "0 401" ]]; then
    echo "   anonymous API call: a complete 401"
  else
    failures+=("an anonymous API call answered '$refusal' (curl exit, HTTP status), not a complete 401")
  fi

  # The image's files, copied out of a container that never starts, and compared here. The
  # SDK's place is asked of the running container, which this script already owns.
  sdk_path=$(bounded 120 docker exec "$NAME" python -c \
    'import workflow_studio_sdk, os; print(os.path.dirname(workflow_studio_sdk.__file__))' \
    2>/dev/null) || sdk_path=""
  if [[ -n $sdk_path ]] &&
    bounded 120 docker create --name "$FILES" "$TAG" >/dev/null 2>&1 &&
    bounded 300 docker cp "$FILES:/app/studio-ui/dist" "$WORK/dist" >/dev/null 2>&1 &&
    bounded 300 docker cp "$FILES:$sdk_path" "$WORK/sdk" >/dev/null 2>&1; then
    if python3 scripts/gate_support.py image-contents --dist "$WORK/dist" \
      --sdk-source packages/workflow-studio-sdk/src/workflow_studio_sdk --sdk-installed "$WORK/sdk" \
      >"$Q/contents.log" 2>&1; then
      echo "   screens, API reference and SDK files: as built"
    else
      failures+=("the image's contents are incomplete; see contents.log once published")
    fi
  else
    failures+=("the image's files could not be copied out to be checked")
  fi

  # No restricted path in the image, looked for by name as root so that no folder is
  # unreadable. A search that fails is a failure, not an empty answer.
  names=$(python3 scripts/gate_support.py restricted-names)
  if found=$(printf '%s\n' "$names" | bounded 300 docker exec -i --user 0 "$NAME" sh -c \
    'while read -r name; do find / -xdev -name "$name" -print || exit 3; done' 2>/dev/null); then
    if [[ -z $found ]]; then
      echo "   restricted paths in the image: none"
    else
      failures+=("a restricted path is in the image")
    fi
  else
    failures+=("the restricted-path search could not run")
  fi
fi

# Publish the quarantined logs only when every container is proved gone, and then only once
# whole and cleared; otherwise discard them.
if ! remove_containers; then
  failures+=("a container could not be proved gone; nothing is published")
  rm -rf "$Q"
elif ! python3 scripts/gate_support.py receipt --directory "$Q" ||
  ! python3 scripts/gate_support.py publish-cleared --quarantine "$Q" --out "$OUT" \
    --root "$ROOT"; then
  failures+=("the logs were not cleared and were discarded")
fi

if ((${#failures[@]})); then
  printf 'FAILED: %s\n' "${failures[@]}"
  exit 1
fi
echo "PASSED"
