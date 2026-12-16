#!/usr/bin/env bash
# Invoked by start.sh after the kit is checked.
set -euo pipefail
umask 077
kit=$1
target=$2
expected=$3
test "$(python3.12 -I -c 'import platform; print(platform.python_version())')" = 3.12.13
test "$(uv --version | cut -d' ' -f2)" = 0.11.16
test "$(node -p 'process.versions.node.split(".")[0]')" = 24
python3.12 --version
uv --version
node --version
npm --version
git --version
git -c gc.auto=0 init -q "$target/studio"
cd "$target/studio"
git bundle verify "$kit/studio.bundle"
git -c gc.auto=0 fetch --no-tags "$kit/studio.bundle" refs/heads/vm-start
test "$(git rev-parse FETCH_HEAD)" = "$expected"
test "$(git rev-list --count FETCH_HEAD)" = 1
git -c gc.auto=0 switch -c vm-integration FETCH_HEAD
test "$(git rev-parse HEAD^{tree})" = "$(cat "$kit/SOURCE_TREE")"
git fsck --full --no-dangling
test ! -e source-of-truth/AZURE_INVENTORY.md
test -z "$(git remote)"
test -z "$(git status --porcelain)"
cmp "$kit/start.sh" scripts/vm/start.sh
cmp "$kit/verify.sh" scripts/vm/verify.sh
mkdir -p .demo-tmp/cache
cp "$kit/uat-3.tar" .demo-tmp/cache/
cp -R "$kit/offline/npm" "$npm_config_cache"
uv venv --offline --python "$(command -v python3.12)" .venv
py=.venv/bin/python
uv export --offline --frozen --all-packages --extra postgres --group dev \
  --no-emit-workspace --no-header --no-annotate >.demo-tmp/requirements.txt
uv pip install --offline --no-index --find-links "$kit/offline/python" --python "$py" \
  --require-hashes -r .demo-tmp/requirements.txt
uv pip install --offline --no-index --find-links "$kit/offline/python" --python "$py" --no-deps \
  -e packages/workflow-studio-sdk -e packages/workflow-studio-server \
  -e packages/workflow-studio-synthetic -e apps/finance-review-desk/backend
uv pip check --python "$py"
(cd studio-ui && npm ci --offline --ignore-scripts --no-audit --no-fund && npm run build)
"$py" - <<'PY'
import os,runpy,secrets,sys
os.environ["STUDIO_STORE_MAC_KEY"]=secrets.token_hex(32)
sys.argv=["scripts/build_api_docs.py","--output","studio-ui/dist/api-docs"]
runpy.run_path(sys.argv[0],run_name="__main__")
PY
"$py" scripts/build_guides.py --output studio-ui/dist/guides
for target_profile in sandbox vm; do
  "$py" -m pipelines.scripts.platform_plan --target "$target_profile"
done
"$py" -m pytest -q -rs --tb=short --junitxml=.demo-tmp/vm-checks.xml deploy/tests \
  studio_tests/test_mock_source_image.py studio_tests/test_platform_wiring.py studio_tests/test_hosted_pricing_composition.py \
  studio_tests/test_pricing_review_catalog.py studio_tests/test_pricing_operation_upgrade.py \
  studio_tests/test_historical_pricing_readback.py studio_tests/test_invoice_journey.py
"$py" - <<'PY'
from xml.etree import ElementTree
cases=ElementTree.parse(".demo-tmp/vm-checks.xml").findall(".//testcase")
if len(cases)!=745 or any(c.find("skipped") is not None for c in cases):
    raise SystemExit("Incomplete integration test run")
PY
"$py" scripts/pricing_v2_cases.py
if command -v bicep >/dev/null; then
  "$py" scripts/vm/check_templates.py
else
  echo 'Bicep pending. Use the approved standalone CLI before infrastructure work.'
fi
if [ ! -x "$STUDIO_BROWSER_EXECUTABLE" ]; then
  echo 'Browser pending. Set STUDIO_BROWSER_EXECUTABLE and run the keyboard check from the VM guide.'
  exit 3
fi
"$py" scripts/vm/keyboard.py
test -z "$(git status --porcelain)"
printf 'Local VM checks passed for %s. Continue in %s/studio.\n' "$expected" "$target"
