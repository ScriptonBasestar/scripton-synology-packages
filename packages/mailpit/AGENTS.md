# Mailpit

This directory contains DSM configuration and operator guidance for a planned
package. Check the [manifest contract](../../docs/package-manifest.md) before
adding a build target.

## Source verification

- The [v1.35.1 release](https://github.com/axllent/mailpit/releases/tag/v1.35.1)
  provides Linux amd64 and arm64 archives. Its [build workflow](https://github.com/axllent/mailpit/blob/v1.35.1/.github/workflows/build-release.yml)
  packages the binary, license and README without detached OpenPGP signatures
  or checksum sidecars. GitHub asset digests alone cannot establish signer identity.
- The GitHub attestation lookup returned HTTP 404 for both Linux archive digests
  on 2026-12-28. Check future releases for a verifiable release attestation or
  detached OpenPGP signatures and checksums before locking. For verified tarballs,
  set `compression = "tar.gz"` and name the exact top-level executable in
  `archive_member`. Never trust a checksum alone.
- For an apt source, verify signed repository metadata, both architectures and
  DSM runtime compatibility. Termux 1.35.1 uses Android's /system/bin/linker64
  on both architectures. Its packages cannot run on DSM.

## Source build assessment

On 2026-12-28 GitHub reported the [v1.35.1 annotated tag](https://api.github.com/repos/axllent/mailpit/git/tags/d654e7e4e5ab201d86a4615e6f0f90c61749cb4c)
and [target commit](https://github.com/axllent/mailpit/commit/e7518f1b9476a67ba824c65bb651438497a02ac1)
as unsigned. Do not treat the commit ID as proof of release authority.
The release workflow uses Go stable with CGO disabled and Node 22. Pin exact
tools, Go and npm inputs, the generated `server/ui/dist` and license generation
before attempting a reproducible build.

## Package boundaries

- The wizard selects a dedicated share and explicit fresh or reuse mode. On fresh
  install reject existing data and require a UI password. On reuse and upgrade
  require the original database and credential file. Never replace either.
- Use loopback listeners for both protocols. Consult the [upstream CLI](https://github.com/axllent/mailpit/blob/v1.35.1/cmd/root.go)
  for the selected release. Keep relay, forwarding, POP3 and external access off.
  Use a private hashed credential file for the UI and API. Check the send API
  separately and keep secrets out of logs and command arguments.
- Once a verified source is available, complete the manifest, license, lifecycle
  scripts and icons. Run `make lock PKG=mailpit`, `make validate`, `make lint`
  and `make build PKG=mailpit` for both architectures. Keep both unverified until
  the operator confirms installation on each device.
