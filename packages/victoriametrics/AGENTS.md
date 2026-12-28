# VictoriaMetrics

- Use the signed Debian sid `victoria-metrics` package for the single-node
  server. The Debian `+ds1` suffix indicates repacking. Keep the full package
  version in the lock and use the numeric upstream version for the channel.
  Lock `libzstd1` from the bookworm suites separately and preserve its private
  library search path. Include both copyright notices.
- The official [release](https://github.com/VictoriaMetrics/VictoriaMetrics/releases/tag/v1.145.0)
  provides checksums for its archives. Verify the Debian archive keys and
  signed indexes rather than trusting those checksums as signatures.
- Follow the setup mode in `src/wizard/` through `src/scripts/postinst`.
  Check the credential file, dedicated storage and marker before reuse.
  Preserve existing storage on upgrade and never log the wizard password.
- Check `src/scripts/start-stop-status` for the loopback address, retention,
  private password file, API authentication and process ownership. The
  [HTTP server](https://github.com/VictoriaMetrics/VictoriaMetrics/blob/v1.145.0/lib/httpserver/httpserver.go)
  serves `/health` without credentials. Keep the additional anonymous-query
  rejection check. Confirm the [password flag](https://github.com/VictoriaMetrics/VictoriaMetrics/blob/v1.145.0/lib/flagutil/password.go)
  still reads a local file on updates.
- Consult the [operator guide](README.md) for recovery and API access. Check
  the embedded frontend independently before advertising a dashboard.
  The package uses the upstream VMUI favicon for its DSM icons.
- Run `make lock PKG=victoriametrics` after changing upstream inputs, followed
  by `make lint`, `make validate` and `make build PKG=victoriametrics`.
  Keep both architectures unverified until installation on each device.
