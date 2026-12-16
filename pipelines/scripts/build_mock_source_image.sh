#!/usr/bin/env bash
# Build 9A's standalone mock source ONCE, from its own recipe, and qualify it in this stage
# (PC-13, PC-16; 05-PLAN.md lane 9A; 07-INFRASTRUCTURE.md section 10).
#
#   build_mock_source_image.sh --ids-dir DIR --platform linux/amd64
#   build_mock_source_image.sh --ids-dir DIR --platform linux/amd64 --wheels /absolute/local/folder
#
# The mock source is a different image from Studio and the broker. It has its own recipe, its own
# target and its own checker, and it is for development and test only: it is never copied to
# production and never deployed there (release-stages.yml, deploy-stage.yml). This script is
# the mock's one build, and `build_release_image.sh` stays the studio's: neither builds the other.
#
# What is fixed here, and not a parameter, so a caller cannot change what is built:
#   recipe     Dockerfile.mock-source (and the Dockerfile.mock-source.dockerignore next to it)
#   target     mock-source
#   context    the repository root
#   name       mockSource, which is its key in the release record and its binding
# The default command is the recipe's own:
#   docker build --pull=false --target mock-source --iidfile "$iidfile" -f Dockerfile.mock-source .
# With --wheels it is the recipe's offline mode, and nothing else is added:
#   docker build --pull=false --network none --platform <target> \
#     --build-context mock_source_wheels=<folder> --build-arg MOCK_SOURCE_OFFLINE=1 \
#     --target mock-source --iidfile ... -f Dockerfile.mock-source .
# The folder is a trusted LOCAL folder of approved wheels, an absolute path of plain characters
# with no link in it, validated before Docker is called (pipeline_support.py mock-wheels). The
# base images are pinned by digest in the recipe itself.
#
# QUALIFICATION IS NOT HERE. The checker of the mock image is 9A's and the integrator's, as
# check_production_image.py is 7H's for studio, and this script does not write one or stand in
# for it. The interface it calls is
#   python3 scripts/check_mock_source_image.py --image-id sha256:<64 hex>
# and exit status 0 means the image is qualified. If that file is not in the repository, this
# stops BEFORE it builds anything, and so leaves no qualified marker, no push can follow, and no
# binding is made: an unqualified mock cannot reach a registry. No local image id is written
# here or anywhere in the pipeline: the id is whatever Docker writes for the build, opaque, and
# checked only for its form.
#
# What this leaves in --ids-dir:
#   mockSource.iid        the id Docker wrote for the build
#   mockSource.platform   what Docker reports for that image, which equals --platform
#   mockSource.qualified  a copy of that id, written only after the checker passed
# Run from the repository root.
set -euo pipefail

name="mockSource"
dockerfile="Dockerfile.mock-source"
target="mock-source"
checker="scripts/check_mock_source_image.py"
ids_dir="" target_platform="" wheels=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --ids-dir) ids_dir=${2:?--ids-dir needs a value}; shift 2 ;;
    --platform) target_platform=${2:?--platform needs a value}; shift 2 ;;
    --wheels) wheels=${2:?--wheels needs a value}; shift 2 ;;
    *) echo "Stop: unknown argument" >&2; exit 2 ;;
  esac
done
[ -n "$ids_dir" ] || { echo "Stop: --ids-dir is required" >&2; exit 2; }
case "$target_platform" in
  linux/amd64 | linux/arm64) ;;
  *) echo "Stop: --platform is linux/amd64 or linux/arm64" >&2; exit 2 ;;
esac
[ -f "$dockerfile" ] || { echo "Stop: the mock source's recipe is not in the repository" >&2; exit 1; }
[ -f "$checker" ] || {
  echo "Stop: there is no checker for the mock source image yet, so it cannot be qualified and is not built" >&2
  exit 1
}
if [ -n "$wheels" ]; then
  python3 pipelines/scripts/pipeline_support.py mock-wheels --path "$wheels"
fi

mkdir -p "$ids_dir"
# A marker from an earlier run must never stand for this build.
rm -f "$ids_dir/$name".*
iidfile="$ids_dir/$name.iid"

if [ -n "$wheels" ]; then
  docker build --pull=false --network none --platform "$target_platform" --build-context "mock_source_wheels=$wheels" --build-arg "MOCK_SOURCE_OFFLINE=1" --target "$target" --iidfile "$iidfile" -f "$dockerfile" .
else
  docker build --pull=false --target "$target" --iidfile "$iidfile" -f "$dockerfile" .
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

python3 "$checker" --image-id "$(cat "$iidfile")"

# Written last. Without it the push step refuses.
cp "$iidfile" "$ids_dir/$name.qualified"
echo "Built and qualified the mock source image"
