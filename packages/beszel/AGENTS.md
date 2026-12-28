# Beszel Hub

The DSM share and privilege templates are preparation for a planned Hub package.
The repository has no buildable manifest for it. Read the
[manifest contract](../../docs/package-manifest.md) before adding one.

## Distribution

- Both Hub assets of [v0.21.2](https://github.com/henrygd/beszel/releases/tag/v0.21.2)
  passed GitHub release attestation verification. Use `github_release = "henrygd/beszel"`,
  `tag_format = "v{version}"`, `compression = "tar.gz"` and `archive_member = "beszel"`.
  The assets are `beszel_linux_amd64.tar.gz` and `beszel_linux_arm64.tar.gz`.
  The selected binaries have ELF machine IDs 62 and 183 respectively and no DT_NEEDED
  entries. This does not establish DSM compatibility. Preserve the upstream license.
- Package the Hub only. The Debian packages in the upstream release are for the agent.
  Complete the offline administrator setup and lifecycle below before enabling builds.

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
- After adding the manifest, run `make lock PKG=beszel`, `make lint`,
  `make validate` and `make build PKG=beszel` for both architectures.
  Keep both architectures unverified until installed on real devices.
