# Beszel Hub

The DSM share and privilege templates are preparation for a planned Hub package.
The repository has no buildable manifest for it. Read the
[manifest contract](../../docs/package-manifest.md) before adding one.

## Distribution

- The [v0.21.2 release](https://github.com/henrygd/beszel/releases/tag/v0.21.2)
  publishes Linux amd64 and arm64 Hub tarballs and a checksum list without
  detached OpenPGP signatures. GitHub release attestations use the
  `https://in-toto.io/attestation/release/v0.2` predicate. The current loader
  supports neither that verification route nor tarball extraction.
- The [build configuration](https://github.com/henrygd/beszel/blob/v0.21.2/.goreleaser.yml)
  produces Debian packages for the agent only. The Debian main pool and
  [WakeMeOps catalog](https://docs.wakemeops.com/packages/) had no Hub package
  on 2026-12-28. Require a supported signed source for both architectures
  before generating the lock. Keep the agent separate from the Hub.

## Installation contract

- Complete the wizard and lifecycle scripts together. Before opening a listener,
  require a valid email and password for fresh installations. The
  [initial migration](https://github.com/henrygd/beszel/blob/v0.21.2/internal/migrations/initial-settings.go)
  reads `BESZEL_HUB_USER_EMAIL` and `BESZEL_HUB_USER_PASSWORD` to create both
  an administrator and a PocketBase superuser. Run migrations offline during
  postinst. Keep credentials out of arguments, logs and persistent settings.
- Check the [first-user route](https://github.com/henrygd/beszel/blob/v0.21.2/internal/hub/api.go)
  and [bootstrap guard](https://github.com/henrygd/beszel/blob/v0.21.2/internal/users/users.go).
  Reject the temporary email `_@b.b`, incomplete setups and missing administrator
  records before starting. Require explicit reuse of intact state for reinstall
  and upgrade. Never reset existing accounts or expose the initial registration page.
- Keep `beszel_data` in the selected share. Preserve the database and Hub keys
  together. Use `serve --http 127.0.0.1:8656` and check `/api/health`.
  Verify first-run state independently of health. Keep the binary read-only and
  use package upgrades for updates.
- With a verified source, run `make lock PKG=beszel`, `make lint`,
  `make validate` and `make build PKG=beszel` for both architectures.
  Keep both architectures unverified until installed on real devices.
