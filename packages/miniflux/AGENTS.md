# Miniflux

- Use the signed Debian sid package for both architectures. The upstream APT
  instructions use `trusted=yes` and the repository's signature policy requires
  the Debian archive instead. Check the [Debian package](https://packages.debian.org/sid/miniflux)
  and the [upstream version](https://github.com/miniflux/v2/releases/tag/2.3.5) separately.
- Inspect `src/scripts/common` and `postinst` for local PostgreSQL access. Require
  a dedicated empty database owned by its matching role before a fresh install.
  The Scripton PostgreSQL wrapper supplies psql. Manual setup uses an existing
  dedicated database. Automatic setup requests only the miniflux database and
  role from PostgreSQL's package issuer through `src/payload/lib/pg_request.py`.
  Keep provisioning limited to fresh installations. Preserve the original share
  on failure and never take over existing objects. Consult the [PostgreSQL guide](../postgresql/AGENTS.md)
  when changing its interface.
- Miniflux's [CLI](https://github.com/miniflux/v2/blob/2.3.5/internal/cli/cli.go)
  runs migrations separately and creates an administrator from file credentials
  before the one-shot refresh command. Use this path only for a new, empty
  database with no feeds. Verify the lowercased account and remove the temporary
  password before writing the completion marker. Keep normal startup free of
  automatic migrations and account creation.
- Check reuse and upgrade against the stored connection, the existing schema and
  administrator. Preserve both the share and the separate database on removal.
  See the [operator guide](README.md) for installation and recovery.
- Run `make lock PKG=miniflux` after changing upstream inputs, followed by
  `make lint`, `make validate` and `make build PKG=miniflux` for both architectures.
  Keep both architectures unverified until installed on the respective NAS devices.
