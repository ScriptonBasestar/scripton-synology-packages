# Valkey

- Check for a local `package.toml` before implementation work. This guide also
  exists on branches without Valkey. The initial package is recorded in the index,
  and commit `aad22dc` adds Forgejo integration. Do not infer local support from either.
- In the implementation, follow `src/wizard/` and `src/scripts/postinst` for setup,
  `src/scripts/instancectl` for lifecycle and `src/payload/lib/valkey_manager.py`
  for manager operations. Check persistence mode, memory limits and ACLs per instance.
- For Forgejo allocation, inspect the consumer's `src/payload/lib/valkey_link.py`
  alongside the provider. Check channel and instance identity, reuse on retry and
  isolation from primary. Disconnecting a consumer preserves its data.
- With the manifest present, run the root static checks and use `make build PKG=valkey`
  for packaging changes. Check operator recovery steps in `docs/valkey.md` at that revision.
