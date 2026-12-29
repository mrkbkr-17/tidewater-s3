#!/usr/bin/env bash
# Builds the release image and what the release attaches (tidewater-console docs/install.md):
#   scripts/build-image.sh [OUT_DIR]        default OUT_DIR: dist/image
# Writes OUT_DIR/tw-s3-VERSION-image.tar (docker save), its .sha256, and install-block.json (the tools
# list's install block for this release). KIT_DIR: a checkout of tidewater-toolkit at the commit in
# uv.lock (CI passes one); without it the kit is cloned over HTTPS into a temporary folder.
# TW_S3_REPO (default: GITHUB_REPOSITORY, else the origin remote) and TW_S3_PORT (default 21102) fill the block.
set -euo pipefail
cd "$(dirname "$0")/.."
out=${1:-dist/image}
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
read -r kit_url rev < <(python3 -c '
import tomllib
lock = tomllib.load(open("uv.lock", "rb"))
src = next(p["source"]["git"] for p in lock["package"] if p["name"] == "tidewater-toolkit")
print(*src.rsplit("#", 1))')
repo=${TW_S3_REPO:-${GITHUB_REPOSITORY:-$(git remote get-url origin | sed -E 's#^.*github.com[:/]##; s#\.git$##')}}
port=${TW_S3_PORT:-21102}
image="tw-s3:$version"
asset="tw-s3-$version-image.tar"

ctx=$(mktemp -d)
trap 'rm -rf "$ctx"' EXIT
if [ -z "${KIT_DIR:-}" ]; then
  git clone -q "$kit_url" "$ctx/kit"
  git -C "$ctx/kit" checkout -q "$rev"
  KIT_DIR="$ctx/kit"
fi
if [ "$(git -C "$KIT_DIR" rev-parse HEAD)" != "$rev" ]; then
  echo "the kit checkout is not at $rev (the commit in uv.lock)" >&2
  exit 1
fi
uv build -q --wheel --out-dir "$ctx/wheels" .
uv build -q --wheel --out-dir "$ctx/wheels" "$KIT_DIR"
# The locked dependencies with their hashes, less the kit (a wheel above) and this package.
uv export -q --frozen --no-dev --no-emit-project --format requirements-txt \
  | awk '/^tidewater-toolkit/ {skip=1; next} skip && /^    / {next} {skip=0; print}' > "$ctx/requirements.txt"
cp Dockerfile "$ctx/Dockerfile"
docker build -q --build-arg VERSION="$version" -t "$image" "$ctx" > /dev/null

# A quick check of the contract before anything is saved.
docker run --rm "$image" --version | grep -q "tw-s3 $version (install contract v1)"
# "|| true": without a cloud the plan step ends with an error code by design; the next line checks it still answers in words.
answer=$(echo '{"contract": "v1", "step": "plan", "cloud": null}' | docker run --rm -i "$image" setup plan || true)
echo "$answer" | grep -q '"message"'

mkdir -p "$out"
docker save "$image" -o "$out/$asset"
sum=$(sha256sum "$out/$asset" | cut -d' ' -f1)
echo "$sum  $asset" > "$out/$asset.sha256"
python3 scripts/install_block.py "$out/install-block.json" "$repo" "v$version" "$asset" "$sum" "$image" "$port"
python3 scripts/install_block.py --check "$out/install-block.json" "$version" > /dev/null
echo "$image  $out/$asset  sha256 $sum"
