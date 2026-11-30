#!/usr/bin/env bash
# build-package-source.sh: write the static DSM Package Center source for GitHub Pages.
# Downloads the released SPK of every current channel (release.yml publishes them first)
# and runs `spkbuild catalog`, so md5/size describe exactly the bytes DSM downloads.
# Usage: build-package-source.sh   (env: GH_TOKEN, GITHUB_REPOSITORY, RUNNER_TEMP, SITE_URL)
# Requires uv, gh and jq.
set -euo pipefail

: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}"
: "${RUNNER_TEMP:?RUNNER_TEMP is required}"
: "${SITE_URL:?SITE_URL is required}"

spkbuild=(uv run --frozen spkbuild)
channels=$("${spkbuild[@]}" list --json)
tags=$(jq -r '.[].tag' <<<"$channels")
test -n "$tags"

dist="$RUNNER_TEMP/package-source-dist"
mkdir "$dist"
while IFS= read -r tag; do
  # A missing release fails here: the source never lists an unpublished package.
  gh release download "$tag" --repo "$GITHUB_REPOSITORY" --pattern '*.spk' --dir "$dist"
  echo "downloaded $tag"
done <<<"$tags"

"${spkbuild[@]}" catalog --dist "$dist" --repo "$GITHUB_REPOSITORY" \
  --site-url "$SITE_URL" --out "$RUNNER_TEMP/site"
