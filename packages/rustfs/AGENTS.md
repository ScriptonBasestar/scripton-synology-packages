# RustFS

Planned only. Do not add a manifest or lock until both target archives have
verifiable provenance. The [1.1.0 release](https://github.com/rustfs/rustfs/releases/tag/1.1.0)
has versioned Linux musl ZIPs, no detached GPG signatures in the asset list,
and immutable=false in release metadata. A digest or a signed source tag alone
does not verify the executable. Check for release attestations or signed apt
metadata before choosing a distribution. Inspect the verified archive layout,
static linking, console assets, and license notices before selecting archive_member.

The [server CLI](https://github.com/rustfs/rustfs/blob/1.1.0/rustfs/src/config/cli.rs)
provides key file options. Keep their contents out of arguments and logs.
Confirm the [disk metadata layout](https://github.com/rustfs/rustfs/blob/1.1.0/crates/ecstore/src/disk/mod.rs)
and both health routes on each supported release. The first-start directory
is consumed before launch. Never recreate it to recover an existing volume.

Use only disposable isolated storage for CI. Exercise rejected fresh/reuse
inputs, missing metadata, interrupted startup, anonymous denial, multipart
upload and authenticated readback. Compare SHA-256 and permissions before
and after restore. Verify port conflicts, DSM ACLs, both wizard languages,
and restart separately on each architecture. Keep both architectures
unverified until operator installation evidence is available.
