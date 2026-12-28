# Memos

The storage wizard, share permissions and initial configuration are preparation
for a planned DSM package. There is no build target until the distribution is
verified under the [manifest contract](../../docs/package-manifest.md).

## Distribution

- The [26.11.3 release](https://github.com/usememos/memos/releases/tag/26.11.3)
  publishes Linux amd64 and arm64 tarballs and checksums. Its
  [release workflow](https://github.com/usememos/memos/blob/26.11.3/.github/workflows/release.yml)
  generates SHA-256 checksums without detached OpenPGP signatures. The Debian
  pool and WakeMeOps catalog had no Memos server package on 2026-12-28.
- Require a signed APT source or signed release artifacts for both architectures.
- The GitHub attestation lookup returned HTTP 404 for both Linux archive digests
  on 2026-12-28. Check future releases for a verifiable release attestation or
  detached OpenPGP signatures and checksums before locking. For verified tarballs,
  set `compression = "tar.gz"` and name the exact top-level executable in
  `archive_member`. Never trust a checksum alone.

## Source build assessment

On 2026-12-28 the [26.11.3 ref](https://api.github.com/repos/usememos/memos/git/ref/tags/26.11.3)
pointed directly to an [unsigned commit](https://github.com/usememos/memos/commit/09a874553a767d0b627c430b896809cf4cf8c3e6).
Require authenticated source before building. Preserve Go 1.27.4 inputs and
the [web setup](https://github.com/usememos/memos/blob/26.11.3/.github/actions/setup-web/action.yml)
with Node 24, pnpm 11.0.1 and `web/pnpm-lock.yaml`. Pin the generated
`server/frontend/dist`, CGO-disabled build flags and version/commit metadata.

## Installation and lifecycle

- Complete the credential wizard and lifecycle scripts together. For fresh setup,
  create a private `memos/` directory in the selected share. Use the
  [configuration CLI](https://github.com/usememos/memos/blob/26.11.3/cmd/memos/config.go)
  to apply `src/payload/share/bootstrap/instance.json` once during `postinst`.
  Run `config apply` with the package's bootstrap directory and the same explicit
  SQLite data directory used by the service. Pass `MEMOS_BOOTSTRAP_PASSWORD`
  only in the child environment and keep it out of arguments and logs.
- The [configuration schema](https://github.com/usememos/memos/blob/26.11.3/docs/design/declarative-configuration.md)
  supports a write-only password and a protected administrator. Verify the
  resulting account, private access and disabled registration before marking
  setup complete. The [first user](https://github.com/usememos/memos/blob/26.11.3/server/api/user_service.go)
  becomes administrator when an instance has no users. Never open a TCP listener
  with an empty database. Check the instance profile and sign-in over a private
  Unix socket if a running server is needed for verification.
- Start with `--config-apply=off`, `--addr=127.0.0.1` and `--port=8661`.
  Require the original [SQLite database](https://github.com/usememos/memos/blob/26.11.3/internal/profile/profile.go)
  and completed setup on reuse or upgrade. Preserve the whole data directory.
  Never replay the bootstrap configuration on existing data.
- With a verified source, run `make lock PKG=memos`, `make lint`, `make validate`
  and `make build PKG=memos` for both architectures. Keep both unverified until
  installed on their respective devices.
