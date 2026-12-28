# Forgejo

- Use the channel entries in `package.toml` for stable and LTS. Check both for
  shared template changes. Keep each instance's HTTP and built-in SSH ports distinct.
- Trace setup from `src/wizard/` to `src/scripts/postinst`. Check existing
  `app.ini` handling on reinstall and upgrade. Keep Git Server available on PATH.
- For manager actions follow `src/payload/app/manager.cgi` to
  `src/scripts/instancectl`. Check primary and additional instances separately.
  Address handling lives in `src/payload/lib/domain_connection.py`.
- SQLite is the default. For PostgreSQL, see the [connection procedure](../../docs/postgresql.md#forgejo-연결).
  Keep each instance's database and credentials separate.
- For cache/session integration check for `src/payload/lib/valkey_link.py` first.
  Where present, consult the [Valkey guide](../valkey/AGENTS.md) for allocation and lifecycle.
- After the root static checks, use `make build PKG=forgejo` for packaging changes.
  Use the [startup checklist](../../docs/forgejo.md#기동-확인) for device verification.
