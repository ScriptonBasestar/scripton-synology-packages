#!/usr/bin/env bash
# Build and publish one GitHub release per channel whose release does not exist yet.
# Tag: <package id>-v<spk version>, e.g. scripton-forgejo-stable-v17.0.4-8. Idempotent: a
# published release is never rebuilt, so bump `revision` to ship a packaging change.
# Requires uv, gh (GH_TOKEN) and jq. No gpg: build trusts the committed lock hashes.
set -euo pipefail

: "${GITHUB_SHA:?GITHUB_SHA is required}"
: "${RUNNER_TEMP:?RUNNER_TEMP is required}"

spkbuild=(uv run --frozen spkbuild)
channels=$("${spkbuild[@]}" list --json)
# Drafts are leftovers of an interrupted run; they are rebuilt below.
releases=$(gh release list --limit 1000 --json tagName,isDraft)

rows=$(jq -c '.[]' <<<"$channels")
test -n "$rows"

published=0
while IFS= read -r row; do
  pkg=$(jq -r .package <<<"$row")
  channel=$(jq -r .channel <<<"$row")
  id=$(jq -r .id <<<"$row")
  spk_version=$(jq -r .spk_version <<<"$row")
  displayname=$(jq -r .displayname <<<"$row")
  tag=$(jq -r .tag <<<"$row")

  state=$(jq -r --arg tag "$tag" \
    'map(select(.tagName == $tag)) | if length == 0 then "missing" elif .[0].isDraft then "draft" else "published" end' \
    <<<"$releases")
  if [ "$state" = published ]; then
    echo "skip: $tag already released"
    continue
  fi
  if [ "$state" = draft ]; then
    echo "removing incomplete draft $tag"
    gh release delete "$tag" --yes
  fi

  out="$RUNNER_TEMP/dist/$id"
  "${spkbuild[@]}" build "$pkg" --channel "$channel" --out "$out"
  "${spkbuild[@]}" release-notes "$pkg" --channel "$channel" --dist "$out" \
    --split-provenance > "$out/summary.md"
  spks=("$out"/*.spk)

  # Upload as a draft first so a failed upload never leaves a public release with
  # missing assets; publishing creates the tag at the built commit.
  gh release create "$tag" "${spks[@]}" "$out/$tag-provenance.md" --draft --target "$GITHUB_SHA" \
    --title "$displayname $spk_version" --notes-file "$out/summary.md"
  # --latest=false only avoids pinning this release as "Latest". GitHub still puts
  # that badge on the full release with the newest commit date.
  gh release edit "$tag" --draft=false --latest=false
  echo "released $tag"
  published=$((published + 1))
done <<<"$rows"

echo "published $published release(s)"
