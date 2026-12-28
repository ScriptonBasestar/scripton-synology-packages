# Immich

Planned DSM package. Only the bilingual share wizard and package permissions are present.
Read the [manifest contract](../../docs/package-manifest.md) before introducing a build target.

## Distribution

Use [upstream v4.0.1](https://github.com/immich-app/immich/tree/v4.0.1) as a reference for dependencies. The [release attachments](https://github.com/immich-app/immich/releases/tag/v4.0.1)
are Android APKs and deployment configuration. The arm64 and x86_64 APKs are
mobile clients, not server binaries. No DSM server payload has been verified.

## Installation and recovery requirements

- Review `docker/docker-compose.yml` for the server, machine learning, Valkey and PostgreSQL with VectorChord. Verify every shipped component and its runtime requirements independently. A PostgreSQL major alone does not establish vector extension compatibility.
- Separate `UPLOAD_LOCATION` from database storage. Never grant this package write access to a different package's database share. Keep external originals read-only. Preserve the database and media at the same recovery point.
- Require private first-admin provisioning and authenticated access before opening a listener. Validate database migrations on isolated copies. Verify restored album membership, original media hashes and cross-user access boundaries.

Keep new installs and explicit reuse separate. Reject partial state without changing it.
Keep both architectures unverified until installation on real hardware.
