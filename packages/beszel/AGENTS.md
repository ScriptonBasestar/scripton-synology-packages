# Beszel Hub

- This package contains the Hub only. Follow the [manifest contract](../../docs/package-manifest.md).
  Verify the [release](https://github.com/henrygd/beszel/releases/tag/v0.21.2) using
  `github_release` and the exact top-level `beszel` member for both architectures.
  Compare the bundled LICENSE with each upstream archive when updating.
- Follow the wizard through `src/scripts/postinst` to `src/payload/lib/bootstrap.py`.
  Check [offline account creation](https://github.com/henrygd/beszel/blob/v0.21.2/internal/migrations/initial-settings.go)
  and the [bootstrap guard](https://github.com/henrygd/beszel/blob/v0.21.2/internal/users/users.go)
  on each upgrade. Keep secrets out of command arguments, output and persistent configuration.
  Never repair an incomplete share or reset credentials automatically.
- Check the SQLite schema, SSH key and completion marker before starting. The
  [first-run endpoint](https://github.com/henrygd/beszel/blob/v0.21.2/internal/hub/api.go)
  must report false independently of the health response. Keep the listener on loopback.
- Run the root lint, validation and public checks and build both arches with
  `make build PKG=beszel`. Keep hardware evidence separate. Confirm that disconnecting
  one registered agent does not interrupt the other and that reinstall retains the Hub key.
