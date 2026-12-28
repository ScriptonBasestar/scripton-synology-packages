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
