#!/usr/bin/env bash
set -euo pipefail

fail() { printf 'pg-integration: %s\n' "$1" >&2; exit 1; }
[[ $(uname -sm) == "Linux x86_64" ]] || fail 'requires a Linux x86_64 runner'
uid=$(id -u)
gid=$(id -g)
[[ $uid != 0 ]] || fail 'use an unprivileged account'
command -v podman >/dev/null || fail 'install rootless Podman on the runner'
[[ $(podman info --format '{{.Host.Security.Rootless}}') == true ]] || fail 'rootless Podman required'
umask 077
mkdir -p build
scratch=$(mktemp -d "$PWD/build/pg-ci.XXXXXXXX")
cleanup() {
    rm -f -- "$scratch/passwd" "$scratch/python3" \
        "$scratch"/scripton-*_x86_64-*.spk "$scratch"/scripton-*_x86_64-*.spk.part
    rmdir "$scratch"
}
trap cleanup EXIT

# Never select a leftover SPK from dist/ or mount the checkout into the guest.
"${UV:-uv}" run --frozen spkbuild build postgresql --arch x86_64 --out "$scratch"
packages=("$scratch"/scripton-postgresql_x86_64-*.spk)
[[ ${#packages[@]} == 1 && -f ${packages[0]} && ! -L ${packages[0]} ]] || fail 'expected one fresh SPK'
sha256sum "${packages[0]}"

# Provide the package identity and DSM Python path only inside the sandbox.
printf 'root:x:0:0:root:/root:/bin/sh\nscripton-postgresql:x:%s:%s:PostgreSQL:/tmp:/bin/sh\n' \
    "$uid" "$gid" >"$scratch/passwd"
printf '%s\n' '#!/bin/sh' 'exec /usr/local/bin/python3 "$@"' >"$scratch/python3"
chmod 755 "$scratch/python3"

image=docker.io/library/python:3.12-bookworm@sha256:1881c05f01b230414fa4b1fc23f0ac4890a34d1ebdfddbf8e06324dc0bf02ff3
run_sandbox() {
podman run --rm --init --userns=keep-id --user "$uid:$gid" --network none --pid private \
    --cap-drop ALL --security-opt no-new-privileges --read-only --pids-limit 128 \
    --tmpfs "/var/packages:rw,exec,nosuid,nodev,mode=1777,size=2g" \
    --tmpfs "/volume1:rw,exec,nosuid,nodev,mode=1777,size=2g" \
    --tmpfs /faults:rw,noexec,nosuid,nodev,mode=1777,size=1m \
    --tmpfs /tmp:rw,exec,nosuid,nodev,mode=1777,size=512m \
    --volume "$scratch/passwd:/etc/passwd:ro" --volume "$scratch/python3:/usr/bin/python3:ro" \
    --volume "${packages[0]}:/package.spk:ro" \
    --volume "$PWD/.github/scripts/pg-runtime-ci.py:/check.py:ro" \
    "$@" "$image" /usr/bin/python3 -I "$entry"
}
entry=/check.py
run_sandbox
if [[ ${1:-} == --stack ]]; then
    # Export only validated readiness values, keeping the checkout outside the guest.
    health=$("${UV:-uv}" run --frozen python - <<'PYTHON'
import json
from pathlib import Path

from spkbuild.manifest import load_package
from spkbuild.scenarios import load_scenarios

cases = load_scenarios(load_package(Path("packages/forgejo")))
if cases.suite != "stack" or not cases.health_path or cases.health_status is None:
    raise SystemExit("forgejo/tests.toml: stack requires health.path and health.status")
if not 200 <= cases.health_status < 300:
    raise SystemExit("forgejo/tests.toml: readiness requires a successful HTTP status")
print(json.dumps([cases.health_path, cases.health_status]))
PYTHON
)
    for pkg in forgejo valkey miniflux; do
        "${UV:-uv}" run --frozen spkbuild build "$pkg" --arch x86_64 --out "$scratch"
    done
    miniflux=("$scratch"/scripton-miniflux_x86_64-*.spk)
    [[ ${#miniflux[@]} == 1 && -f ${miniflux[0]} && ! -L ${miniflux[0]} ]] || fail 'expected one Miniflux SPK'
    run_sandbox --env TEST_MINIFLUX=1 --volume "${miniflux[0]}:/miniflux.spk:ro" \
        --volume "$PWD/packages/miniflux/package.toml:/miniflux.toml:ro"
    mounts=(
        --volume "$PWD/.github/scripts/stack-runtime.py:/stack.py:ro"
        --volume "$PWD/packages/forgejo/package.toml:/forgejo.toml:ro"
    )
    for name in forgejo-lts forgejo-stable valkey; do
        files=("$scratch"/scripton-"$name"_x86_64-*.spk)
        [[ ${#files[@]} == 1 && -f ${files[0]} && ! -L ${files[0]} ]] || fail "expected one $name SPK"
        mounts+=(--volume "${files[0]}:/$name.spk:ro")
    done
    entry=/stack.py
    for channel in lts stable; do
        run_sandbox --env "STACK_CHANNEL=$channel" --env "FORGEJO_HEALTH=$health" "${mounts[@]}"
    done
fi
