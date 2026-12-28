# Gatus

- Use the signed Debian `sid` selection in `package.toml`. The upstream release
  workflow publishes images. Lock the Debian binary for both architectures with
  `make lock PKG=gatus` and check the ELF gate with `make build PKG=gatus`.
  Keep Debian service and account setup out of the payload.
- Trace the dedicated share from `src/wizard/` through `src/conf/resource` to
  `src/scripts/postinst`. Preserve the existing configuration and SQLite history.
  Before changing the startup path, check the relative SQLite path and working directory.
- Keep the listener on NAS loopback and the default probe local. Do not advertise
  a LAN shortcut or open a firewall port. Verify readiness at `/health` and confirm
  process identity before stopping a daemon. Consult the [operator guide](README.md)
  for authentication and the limits of upstream API protection.
- When changing alerts, inspect only the integration being changed. The ntfy provider
  needs an explicit server URL to avoid the public default. Keep tokens out of logs.
- Run `make validate` and `make lint` at the root. Keep both architectures marked
  unverified until the operator confirms installation on the corresponding hardware.
