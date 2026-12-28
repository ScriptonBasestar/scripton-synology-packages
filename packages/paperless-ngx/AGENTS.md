# Paperless-ngx

Planned DSM package. Only the bilingual share wizard and package permissions are present.
Read the [manifest contract](../../docs/package-manifest.md) before introducing a build target.

## Distribution

Use [upstream v3.6.3](https://github.com/paperless-ngx/paperless-ngx/tree/v3.6.3) as a reference for dependencies. The [release](https://github.com/paperless-ngx/paperless-ngx/releases/tag/v3.6.3)
has one application archive, `paperless-ngx-v3.6.3.tar.xz`. On 2026-12-28 it had
no detached signature asset and the GitHub attestation lookup for its digest
returned HTTP 404. The archive digest alone does not establish publisher identity.

## Installation and recovery requirements

- Check `docker/compose/docker-compose.sqlite.yml` and the [bare-metal guide](https://docs.paperless-ngx.com/bare-metal/). Verify the release tar.xz, Python dependencies, OCR tools, language data and broker for both architectures before adding a target.
- Separate consumption, export, media and application data. Keep SQLite local. The consume directory is a queue, never a mount of the original library. Isolate broker access and avoid exposing it to the LAN.
- Create the administrator privately before web startup. Start consumers only after migrations and broker readiness. Quiesce all writers for a consistent backup and verify searchable text and original file hashes after restore.

Keep new installs and explicit reuse separate. Reject partial state without changing it.
Keep both architectures unverified until installation on real hardware.
