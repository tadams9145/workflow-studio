#!/usr/bin/env bash
# Build the promotable image ONCE, as the Dockerfile's explicit `production` target, and qualify
# it in this stage (PC-13; 05-PLAN.md lane 7H; 07-INFRASTRUCTURE.md section 10).
#
#   build_release_image.sh --name studio --dockerfile Dockerfile --context . --ids-dir DIR \
#       --platform linux/amd64
#   build_release_image.sh ... --offline-cache /absolute/local/cache --ui-platform linux/amd64
#
# One image, one build. The broker is this same image started with another command
# (06-SPECS.md section 4.3), so there is no second build for it: a deployment gives the broker
# the studio digest. Only `--name studio` is accepted.
#
# The default command and the checker are the ones agreed with lane 7H:
#   docker build --pull=false --target production --iidfile "$iidfile" -f Dockerfile .
#   python3 scripts/check_production_image.py --image-id "$(cat "$iidfile")"
# The local image id is the engine's immutable identifier for the image, and is OPAQUE here:
# it is checked only for its form. Depending on the engine it is an image configuration digest,
# or, on Docker Desktop with the containerd image store, the local OCI index digest, which is
# distinct from the platform manifest digest and from the config digest. Nothing here derives
# anything from its value or expects it to equal any other digest. The checker takes it and
# nothing else. Nothing later builds again, rescans a different image or re-qualifies one: every
# later step takes the id from this script's marker, and every later stage takes the registry
# manifest digest that the push step reads back and binds to it (push_release_image.sh).
#
# THE TRUSTED OFFLINE BUILD. With --offline-cache, the build is the mode lane 7H verified:
#   docker build --pull=false --network none --platform <target> \
#     --build-context offline-cache=<cache> --build-arg STUDIO_PYTHON_BASE=<pin> \
#     --build-arg STUDIO_UV_BASE=<pin> --build-arg STUDIO_UI_PLATFORM=<ui platform> \
#     --target production --iidfile ... -f ... <context>
# - The cache is a trusted LOCAL folder given by the operator. It must be an absolute path of
#   plain characters, a real folder with no link in it, holding wheels/ and npm/_cacache/. It
#   cannot be a remote address, a base image or a repository, because those are also build
#   contexts.
# - The two base images are pins by digest, read from pipelines/base-image-pins.json. They are
#   not options, so a caller cannot pass one.
# - The platform is the release target's, passed explicitly because the cache was made for it;
#   what Docker then reports for the image must still equal it.
# - --offline-cache and --ui-platform go together. Nothing else can be added to the command:
#   there is no way to hand Docker an option, and nothing here is built from the environment.
# Without --offline-cache the build is the default command above, unchanged.
#
# The platform is the TARGET's (what the release will be deployed on), and the image must be
# that. What Docker reports for the image is what is recorded and compared, so a smoke receipt
# made elsewhere, on another architecture, is evidence about that image only. Nothing here
# reads one: the promotable artifact passes its own checker, here.
#
# The target is not a parameter. The caller cannot choose it, and the sandbox and tester image
# is not built here: that is the default target, checked by scripts/gate_image_check.sh in the
# root pipeline's ImageCheck stage, and it is never promoted.
#
# What this leaves in --ids-dir, per image name:
#   NAME.iid        the id Docker wrote for the build
#   NAME.platform   what Docker reports for that image, which equals --platform
#   NAME.qualified  a copy of that id, written only after the checker passed
# Nothing in either file is a secret. Run from the repository root.
set -euo pipefail

name="" dockerfile="" context="" ids_dir="" target_platform="" offline_cache="" ui_platform=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --name) name=${2:?--name needs a value}; shift 2 ;;
    --dockerfile) dockerfile=${2:?--dockerfile needs a value}; shift 2 ;;
    --context) context=${2:?--context needs a value}; shift 2 ;;
    --ids-dir) ids_dir=${2:?--ids-dir needs a value}; shift 2 ;;
    --platform) target_platform=${2:?--platform needs a value}; shift 2 ;;
    --offline-cache) offline_cache=${2:?--offline-cache needs a value}; shift 2 ;;
    --ui-platform) ui_platform=${2:?--ui-platform needs a value}; shift 2 ;;
    *) echo "Stop: unknown argument" >&2; exit 2 ;;
  esac
done
case "$name" in
  studio) ;;
  *) echo "Stop: only the studio image is built here: the broker is that image" >&2; exit 2 ;;
esac
[ -n "$dockerfile" ] && [ -n "$context" ] && [ -n "$ids_dir" ] || { echo "Stop: --dockerfile, --context and --ids-dir are required" >&2; exit 2; }
case "$target_platform" in
  linux/amd64 | linux/arm64) ;;
  *) echo "Stop: --platform is linux/amd64 or linux/arm64" >&2; exit 2 ;;
esac
if { [ -n "$offline_cache" ] && [ -z "$ui_platform" ]; } || { [ -z "$offline_cache" ] && [ -n "$ui_platform" ]; }; then
  echo "Stop: the offline cache and its UI platform go together" >&2; exit 2
fi
if [ -n "$offline_cache" ]; then
  python3 pipelines/scripts/pipeline_support.py offline-inputs --cache "$offline_cache" --ui-platform "$ui_platform"
  python_base=$(python3 pipelines/scripts/pipeline_support.py base-pin --name pythonBase)
  uv_base=$(python3 pipelines/scripts/pipeline_support.py base-pin --name uvBase)
fi

mkdir -p "$ids_dir"
# A marker from an earlier run must never stand for this build.
rm -f "$ids_dir/$name".*
iidfile="$ids_dir/$name.iid"

if [ -n "$offline_cache" ]; then
  docker build --pull=false --network none --platform "$target_platform" --build-context "offline-cache=$offline_cache" --build-arg "STUDIO_PYTHON_BASE=$python_base" --build-arg "STUDIO_UV_BASE=$uv_base" --build-arg "STUDIO_UI_PLATFORM=$ui_platform" --target production --iidfile "$iidfile" -f "$dockerfile" "$context"
else
  docker build --pull=false --target production --iidfile "$iidfile" -f "$dockerfile" "$context"
fi

# The id is in its one form before it reaches the checker or a shell.
python3 pipelines/scripts/pipeline_support.py check-image-id --file "$iidfile"

# The platform Docker reports for this very image, before the checker is spent on it.
docker image inspect --format '{{.Os}}/{{.Architecture}}' "$(cat "$iidfile")" > "$ids_dir/$name.platform"
python3 pipelines/scripts/pipeline_support.py check-platform --file "$ids_dir/$name.platform"
platform=$(cat "$ids_dir/$name.platform")
[ "$platform" = "$target_platform" ] || {
  echo "Stop: the image was built for another platform than the release target" >&2
  exit 1
}

python3 scripts/check_production_image.py --image-id "$(cat "$iidfile")"

# Written last. Without it the push step refuses.
cp "$iidfile" "$ids_dir/$name.qualified"
echo "Built and qualified the production image for $name"
