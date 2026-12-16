#!/usr/bin/env bash
# Tell the pipeline whether a folder may be published.
#
#   scripts/gate_publishable.sh VARIABLE FOLDER
#
# Sets the pipeline variable VARIABLE to true only when FOLDER is certified: published by
# scripts/gate_support.py publish-cleared, whole against its receipt and unchanged since.
# Otherwise it is set to false, and the pipeline's publication step, which runs only when
# the variable is true, publishes nothing. This holds on failure paths too.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
VARIABLE=${1:?Give the pipeline variable to set}
FOLDER=${2:?Give the folder to publish}
value=false
if [[ -d $FOLDER ]] && python3 scripts/gate_support.py verify-certified "$FOLDER"; then
  value=true
fi
echo "##vso[task.setvariable variable=$VARIABLE]$value"
if [[ $value == false ]]; then
  echo "$FOLDER is not certified, so it is not published."
fi
