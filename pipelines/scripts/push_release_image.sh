#!/usr/bin/env bash
# Push the qualified image by its verified local id, read back the registry manifest digest,
# and bind the two (PC-13, PC-16; 07-INFRASTRUCTURE.md section 10).
#
#   push_release_image.sh --name studio --repository studio --registry-server SERVER \
#       --build-id N --ids-dir DIR --bindings FILE --commit SHA --platform linux/amd64
#
# Run inside a signed-in Azure CLI step: it never signs in, and it never signs. The step that
# calls it signs the digest this script wrote, with the key in the vault.
#
# The local id and the registry's manifest digest are different values. The id is the local
# engine's immutable identifier for the image and is OPAQUE here: an image configuration digest
# on some engines, and on Docker Desktop with the containerd image store the local OCI index
# digest, distinct from the platform manifest digest and from the config digest. The digest is
# of the manifest the registry holds, read back explicitly after the push, and is what is
# signed, copied and deployed. They are not equal by rule, so this script never compares them
# and never derives one from the other. It makes sure instead that what is pushed is what was
# qualified:
#   1. the marker written by build_release_image.sh after the checker passed holds the id
#      that the build wrote;
#   2. the tag is made from that id, and still resolves to it just before the push;
#   3. the platform of the tagged image is the one recorded at qualification, which is the
#      release target's, and is recorded with the binding;
#   4. exactly one digest of this repository is read back, and it is recorded beside the id.
#
# What this leaves in --ids-dir:  NAME.pushed  the full reference to sign: SERVER/REPO@sha256:...
# What it adds to --bindings:    the id, the reference without the server, the platform, the
#                                target (the one that name is built as: `production` for studio,
#                                `mock-source` for the mock source) and the qualification, once
#                                for this name.
set -euo pipefail

name="" repository="" server="" build_id="" ids_dir="" bindings="" commit="" platform=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --name) name=${2:?--name needs a value}; shift 2 ;;
    --repository) repository=${2:?--repository needs a value}; shift 2 ;;
    --registry-server) server=${2:?--registry-server needs a value}; shift 2 ;;
    --build-id) build_id=${2:?--build-id needs a value}; shift 2 ;;
    --ids-dir) ids_dir=${2:?--ids-dir needs a value}; shift 2 ;;
    --bindings) bindings=${2:?--bindings needs a value}; shift 2 ;;
    --commit) commit=${2:?--commit needs a value}; shift 2 ;;
    --platform) platform=${2:?--platform needs a value}; shift 2 ;;
    *) echo "Stop: unknown argument" >&2; exit 2 ;;
  esac
done
for value in "$name" "$repository" "$server" "$build_id" "$ids_dir" "$bindings" "$commit" "$platform"; do
  [ -n "$value" ] || { echo "Stop: every argument is required" >&2; exit 2; }
done
case "$build_id" in *[!0-9]*) echo "Stop: the build id is a number" >&2; exit 2 ;; esac
# The two images that are built and qualified here. The broker is the studio image, and has none.
case "$name" in
  studio | mockSource) ;;
  *) echo "Stop: only the studio image and the mock source are pushed here" >&2; exit 2 ;;
esac

[ -f "$ids_dir/$name.iid" ] && [ -f "$ids_dir/$name.qualified" ] && [ -f "$ids_dir/$name.platform" ] || {
  echo "Stop: the image was not built and qualified in this job" >&2
  exit 1
}
id=$(cat "$ids_dir/$name.iid")
python3 pipelines/scripts/pipeline_support.py check-image-id --file "$ids_dir/$name.iid"
[ "$(cat "$ids_dir/$name.qualified")" = "$id" ] || {
  echo "Stop: the qualified id differs from the id that was built" >&2
  exit 1
}

python3 pipelines/scripts/pipeline_support.py check-platform --file "$ids_dir/$name.platform"
[ "$(cat "$ids_dir/$name.platform")" = "$platform" ] || {
  echo "Stop: the image was qualified for another platform than the release target" >&2
  exit 1
}

remote="$server/$repository"
tag="$remote:build-$build_id"
docker tag "$id" "$tag"
[ "$(docker image inspect --format '{{.Id}}' "$tag")" = "$id" ] || {
  echo "Stop: the tag no longer resolves to the image that was qualified" >&2
  exit 1
}
[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$tag")" = "$platform" ] || {
  echo "Stop: the tagged image is not for the release target's platform" >&2
  exit 1
}
docker push "$tag" > /dev/null

# By repository, never by position: an image may carry digests of other repositories.
digests=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$tag" | grep -F "$remote@sha256:" || true)
[ -n "$digests" ] && [ "$(printf '%s\n' "$digests" | wc -l | tr -d ' ')" = "1" ] || {
  echo "Stop: the push did not leave exactly one digest of this repository" >&2
  exit 1
}
pushed=$digests

python3 pipelines/scripts/pipeline_support.py record-binding --out "$bindings" --name "$name" \
  --image-id-file "$ids_dir/$name.iid" --reference "${pushed#"$server"/}" --commit "$commit" --platform "$platform"
printf '%s\n' "$pushed" > "$ids_dir/$name.pushed"
echo "Pushed $name and bound its manifest digest to the qualified local id"
