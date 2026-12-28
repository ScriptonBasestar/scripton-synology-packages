# Grafana OSS

- Select only the `grafana` package from the [official APT repository](https://apt.grafana.com/).
  Verify the published primary fingerprint and both signed indexes. Keep the upstream
  AGPL license in `LICENSE` and ship the upstream notice. The official .deb has no
  Debian copyright file. The original asset URL and archive URL use the same repository.
- Use `usr/share/grafana` as the application home. Keep the public frontend, defaults,
  provisioning examples and bundled plugins under that home. Override the data and
  writable plugin paths independently. See the [path settings](https://github.com/grafana/grafana/blob/v13.4.1/pkg/setting/setting.go#L1637-L1641).
- Trace new installation from `src/wizard/` to `src/scripts/postinst` and its private
  Unix socket. Verify authenticated admin access before marking setup complete. Keep the initial password and random encryption key
  in private files. Use the [file provider](https://github.com/grafana/grafana/blob/v13.4.1/pkg/setting/expanders.go)
  to avoid passing secrets in arguments or environment values. Remove the bootstrap
  file before recording completion. Preserve the key with SQLite data.
- The [SQL store](https://github.com/grafana/grafana/blob/v13.4.1/pkg/services/sqlstore/sqlstore.go#L228-L263)
  creates the first administrator only when the user table is empty and creation is enabled.
  Never start with default credentials. Reject missing database state after bootstrap.
  Check [HTTP readiness](https://github.com/grafana/grafana/blob/v13.4.1/pkg/api/http_server.go#L807-L820)
  separately from login. Keep anonymous access, signup and external snapshots disabled.
- Read the [operator guide](README.md) for the optional VictoriaMetrics connection.
  Keep credentials in Grafana's own database and do not depend on another package's share.
- Run `make lock PKG=grafana` after upstream changes, then `make lint`, `make validate`
  and `make build PKG=grafana` for both architectures. Keep both unverified until
  installed on their respective devices.
