#!/usr/bin/env bash
set -euo pipefail

# Only a hosted Linux runner with a freshly built SPK should call this script.
[[ ${GITHUB_ACTIONS:-} == true && $(uname -sm) == "Linux x86_64" && $(id -u) != 0 ]]
packages=(dist/scripton-postgresql_x86_64-*.spk)
[[ ${#packages[@]} == 1 && -f ${packages[0]} ]]
uid=$(id -u)
gid=$(id -g)
scratch=$(mktemp -d "${RUNNER_TEMP:?}/pg-ci.XXXXXXXX")
trap 'rm -f "$scratch/passwd" "$scratch/python3"; rmdir "$scratch"' EXIT

# Provide the package identity and DSM Python path only inside the sandbox.
printf 'root:x:0:0:root:/root:/bin/sh\nscripton-postgresql:x:%s:%s:PostgreSQL:/tmp:/bin/sh\n' \
    "$uid" "$gid" >"$scratch/passwd"
printf '%s\n' '#!/bin/sh' 'exec /usr/local/bin/python3 "$@"' >"$scratch/python3"
chmod 755 "$scratch/python3"

image=docker.io/library/python:3.12-bookworm@sha256:1881c05f01b230414fa4b1fc23f0ac4890a34d1ebdfddbf8e06324dc0bf02ff3
podman run --rm --init --userns=keep-id --user "$uid:$gid" --network none --pid private \
    --cap-drop ALL --security-opt no-new-privileges --read-only --pids-limit 128 \
    --tmpfs "/var/packages:rw,exec,nosuid,nodev,mode=0700,uid=$uid,gid=$gid,size=2g" \
    --tmpfs "/volume1:rw,exec,nosuid,nodev,mode=0700,uid=$uid,gid=$gid,size=2g" \
    --tmpfs /tmp:rw,exec,nosuid,nodev,mode=1777,size=512m \
    --volume "$scratch/passwd:/etc/passwd:ro" --volume "$scratch/python3:/usr/bin/python3:ro" \
    --volume "$PWD/${packages[0]}:/package.spk:ro" \
    --volume "$PWD/.github/scripts/pg-runtime-ci.py:/check.py:ro" \
    "$image" /usr/bin/python3 -I /check.py
