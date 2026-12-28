# VictoriaLogs

The DSM templates prepare storage and retention choices for a planned single-node
server. Read the [manifest contract](../../docs/package-manifest.md) before adding
a build target.

## Distribution

- The [v1.57.0 release](https://github.com/VictoriaMetrics/VictoriaLogs/releases/tag/v1.57.0)
  publishes Linux amd64 and arm64 archives with checksum text. Neither archive has
  a detached OpenPGP signature.
- The GitHub attestation lookup returned HTTP 404 for both Linux archive digests
  on 2026-12-28. Check future releases for a verifiable release attestation or
  detached OpenPGP signatures and checksums before locking. For verified tarballs,
  set `compression = "tar.gz"` and name the exact top-level executable in
  `archive_member`. Never trust a checksum alone.
- The Debian main pool and [WakeMeOps catalog](https://docs.wakemeops.com/packages/)
  had no VictoriaLogs entry on 2026-12-28. Check for signed repository metadata
  and both architectures before selecting an apt source. Keep the server separate
  from the enterprise release and the vlutils tools.
- Once a supported source is available, add the manifest, original license, icons
  and lifecycle scripts. Run `make lock PKG=victorialogs`, `make lint`,
  `make validate` and `make build PKG=victorialogs` for both architectures.
  Keep both architectures unverified until installed on real devices.

## Source build assessment

On 2026-12-28 a shallow fetch of the official v1.57.0 tag passed Git object
integrity checks. Local OpenPGP verification of both objects reported the same
primary fingerprint, `7958688EAD03F2C42E2AD67B746D8D0E266CD0E5`.

- Tag object: `cfe6a654cf6bde3f63537f186c2ca770c20d8c6e`
- [Commit](https://github.com/VictoriaMetrics/VictoriaLogs/commit/0df6f2010a95c35d879a5d4a0854dd808a5f6010): `0df6f2010a95c35d879a5d4a0854dd808a5f6010`
- Tree: `88920e618048354762a1aaacb4ea641cc582e093`

The [public key](https://github.com/func25.gpg) came from the committer's
GitHub account. This is observed evidence only. Confirm release signing
authority independently before pinning. These signatures do not cover the
published Linux archives.

For the community server use `app/victoria-logs`, Go 1.27.5, the signed vendor
tree and the embedded `app/vlselect/vmui` assets. The [production recipes](https://github.com/VictoriaMetrics/VictoriaLogs/blob/v1.57.0/deployment/docker/Makefile)
use CGO on both targets, `x86_64-linux-gnu-gcc` or `aarch64-linux-gnu-gcc`,
`-trimpath`, `-buildvcs=false`, static external linking and `netgo osusergo`.
Pin `DATEINFO_TAG` and `BUILDINFO_TAG` from the [root Makefile](https://github.com/VictoriaMetrics/VictoriaLogs/blob/v1.57.0/Makefile)
instead of deriving them from wall time and local Git state. The two pinned Go/GCC images have local archives.
Use `source-builder victorialogs` to check those inputs. No VictoriaLogs build
was run. Keep `source-build victorialogs` gated on verified release authority
and a matching source lock. It compares two offline builds per target.

Use `uv run --frozen spkbuild source-lock victorialogs --inspect` to recheck
[source.toml](source.toml). Keep this file inspection-only until the primary
key's release authority and both archived builder inputs have independent
evidence. Never promote a profile key on the basis of a successful inspection.
The source lock does not authorize an SPK build or replace the release lock.

## Setup and lifecycle

- For fresh installs require an empty dedicated share, create `victorialogs/data`
  and save the validated `wizard_retention` choice in `victorialogs/retention`.
  Accept only `7d`, `14d` or `30d`. Mark setup complete after both are ready.
  On explicit reuse or upgrade require intact state and use the stored retention.
  Never reset retention from the wizard or create replacement data on upgrade.
- Pass `-httpListenAddr=127.0.0.1:@PORT_HTTP@`, `-storageDataPath` and
  `-retentionPeriod` explicitly. The [server entry point](https://github.com/VictoriaMetrics/VictoriaLogs/blob/v1.57.0/app/victoria-logs/main.go)
  defaults to all interfaces. Confirm the service process and `/health` before
  reporting readiness. Wait for graceful shutdown before a backup or upgrade.
- Check the [storage flags](https://github.com/VictoriaMetrics/VictoriaLogs/blob/v1.57.0/app/vlstorage/main.go)
  and the [operator guide](README.md). Retention removes old logs automatically.
  Keep the service on loopback and restrict access to the whole API before proxying.
