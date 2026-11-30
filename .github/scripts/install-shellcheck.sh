#!/usr/bin/env bash
# Install a pinned ShellCheck so CI lints exactly like a developer machine.
# The runner image ships an older apt build whose findings differ (e.g. SC2015).
set -euo pipefail

version=0.11.0
sha256=8c3be12b05d5c177a04c29e3c78ce89ac86f1595681cab149b65b97c4e227198
asset="shellcheck-v${version}.linux.x86_64.tar.xz"
dir="$RUNNER_TEMP/shellcheck"

mkdir -p "$dir"
curl -fsSL -o "$dir/$asset" \
  "https://github.com/koalaman/shellcheck/releases/download/v${version}/${asset}"
echo "$sha256  $dir/$asset" | sha256sum --check --strict
tar -xJf "$dir/$asset" -C "$dir" --strip-components=1 "shellcheck-v${version}/shellcheck"

installed=$("$dir/shellcheck" --version | sed -n 's/^version: //p')
if [ "$installed" != "$version" ]; then
  echo "error: expected shellcheck $version, got '$installed'" >&2
  exit 1
fi
echo "$dir" >>"$GITHUB_PATH"
