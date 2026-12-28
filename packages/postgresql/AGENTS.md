# PostgreSQL

- Trace PGDG and Debian selections in `package.toml`. PGDG `main` supplies
  `libpq5` from the newest major. Check the ELF report for every target architecture.
- Follow `src/scripts/preinst` and `postinst` for cluster reuse, then
  `start-stop-status` for startup. Preserve existing clusters and operator overrides.
  Keep the package ID stable across runtime majors. Check the pinned runtime
  catalog and require explicit migration for major changes. See [upgrades](../../docs/postgresql.md#업그레이드).
- Inspect `src/payload/bin/pg` for application provisioning and
  `src/payload/bin/pg-app-backup` for dump verification and restore to a new login.
  Consumers use loopback TCP with their own database and role. Avoid DSM's system socket.
- After the root static checks, use `make build PKG=postgresql` for packaging changes.
  Distinguish archive integrity from an actual [restore](../../docs/postgresql.md#백업과-복원).
