# Forgejo

- Use the channel entries in `package.toml` for stable and LTS. Check both for
  shared template changes. Keep each instance's HTTP and built-in SSH ports distinct.
- Trace setup from `src/wizard/` to `src/scripts/postinst`. Check existing
  `app.ini` handling on reinstall and upgrade. Keep Git Server available on PATH.
- For manager actions follow `src/payload/app/manager.cgi` to
  `src/scripts/instancectl`. Check primary and additional instances separately.
  Address handling lives in `src/payload/lib/domain_connection.py`.
- Check wizard detection of PostgreSQL before assuming SQLite. See the [connection procedure](../../docs/postgresql.md#forgejo-설치-시-자동-발급).
  Auto-provision only the initial primary on PostgreSQL 16–19. For additional instances
  or PostgreSQL 15, use separately prepared credentials and databases.
- For cache/session integration check for `src/payload/lib/valkey_link.py` first.
  Where present, consult the [Valkey guide](../valkey/AGENTS.md) for allocation and lifecycle.
- After the root static checks, use `make build PKG=forgejo` for packaging changes.
  Use the [startup checklist](../../docs/forgejo.md#기동-확인) for device verification.
