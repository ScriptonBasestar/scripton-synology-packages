# ntfy

- Use `package.toml` and the signed APT lock for the executable. The official
  Debian package contains no copyright file. Keep the matching upstream Apache
  license in `LICENSE` and check it when changing the upstream release.
- Check both forms generated from `src/wizard/install.toml` against
  `src/scripts/postinst`. A fresh installation initializes an empty SQLite file
  through `ntfy user add` before starting any listener. Reuse requires the
  completion marker and existing user database.
- Follow `src/scripts/common` and `start-stop-status` for share discovery and
  startup. Keep the optional lifecycle identity check for the exact ntfy
  arguments and configuration path. The server runs in its data directory. Keep the loopback listener,
  default access denial and disabled signup in `src/payload/share/server.yml`.
  Never pass passwords as command arguments or write them to logs.
- When changing the configuration template, account for retained copies in
  `ntfy/server.yml` on existing shares. Preserve operator data and handle
  compatibility explicitly before changing the template.
- Run the root static checks and `make build PKG=ntfy` for both architectures.
  For device checks follow the [operator guide](README.md).
