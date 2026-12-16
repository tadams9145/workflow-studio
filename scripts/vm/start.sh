#!/usr/bin/env bash
# Run from the verified, extracted kit. The resulting repository has no remote.
set -euo pipefail
umask 077
die() { printf 'Stopped. %s\n' "$1" >&2; exit 1; }
kit=$(cd "$(dirname "$0")" && pwd -P)
cd "$kit"
[ "$#" -eq 1 ] || die "Pass the absolute path of a new private workspace."
target=$1
case "$target" in /*) ;; *) die "Use an absolute directory path.";; esac
case "$target" in /mnt/[a-zA-Z]/*|/mnt/[a-zA-Z]) die "Use the Linux filesystem under home.";; esac
[ ! -e "$target" ] && [ ! -L "$target" ] || die "This destination already exists. Choose a new one."
for cmd in git tar cmp; do command -v "$cmd" >/dev/null || die "Missing $cmd"; done
case "$(uname -sm)" in
  Linux\ x86_64)
    [ "$(id -u)" != 0 ] || die "Use an ordinary Linux user."
    libc=$(getconf GNU_LIBC_VERSION) || die "Use a glibc distribution."
    [[ "$libc" =~ ^glibc[[:space:]]([0-9]+)\.([0-9]+)$ ]] || die "Cannot verify glibc."
    (( BASH_REMATCH[1] > 2 || (BASH_REMATCH[1] == 2 && BASH_REMATCH[2] >= 28) )) || die "Use glibc 2.28 or newer."
    for cmd in sha256sum xz; do command -v "$cmd" >/dev/null || die "Missing $cmd"; done
    sha256sum -c SHA256SUMS >/dev/null
    ;;
  Darwin\ arm64) shasum -a 256 -c SHA256SUMS >/dev/null ;;
  *) die "Use Linux x86-64 with glibc or an Apple silicon rehearsal host.";;
esac
expected=$(cat SOURCE_COMMIT)
[[ "$expected" =~ ^[a-f0-9]{40}$ ]] || die "Invalid source pin."
mkdir "$target"
target=$(cd "$target" && pwd -P)
mkdir "$target/home" "$target/tools"
# A clean shell prevents an ambient cloud or package configuration reaching tests.
if [ "$(uname -s)" = Linux ]; then
  tar -xzf runtime/cpython-3.12.13+20260510-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz -C "$target/tools"
  tar -xJf runtime/node-v24.22.2-linux-x64.tar.xz -C "$target/tools"
  export PATH="$target/tools:$target/tools/python/bin:$target/tools/node-v24.22.2-linux-x64/bin:$PATH"
  python3.12 -I - "$target/tools/uv" runtime/uv-0.11.16-*.whl <<'PY'
from pathlib import Path
import sys, zipfile
file = Path(sys.argv[1])
with zipfile.ZipFile(sys.argv[2]) as w:
    file.write_bytes(w.read("uv-0.11.16.data/scripts/uv"))
file.chmod(0o700)
PY
fi
browser=${STUDIO_BROWSER_EXECUTABLE:-}
if [ -z "$browser" ]; then
  for name in chromium chromium-browser google-chrome google-chrome-stable; do
    if command -v "$name" >/dev/null; then browser=$(command -v "$name"); break; fi
  done
fi
exec env -i PATH="$PATH" HOME="$target/home" TMPDIR="$target/home" LANG=C.UTF-8 \
  STUDIO_BROWSER_EXECUTABLE="$browser" GIT_TERMINAL_PROMPT=0 LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false \
  UV_CACHE_DIR="$target/home/uv-cache" UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_OFFLINE=1 \
  PYTHONDONTWRITEBYTECODE=1 npm_config_offline=true npm_config_cache="$target/home/npm" \
  bash "$kit/verify.sh" "$kit" "$target" "$expected"
