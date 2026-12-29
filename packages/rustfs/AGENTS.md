# RustFS

Community DSM packaging, verification B. The approved 1.1.0 Linux musl ZIPs
contain one static executable named rustfs. Recheck the release metadata,
versioned URLs, architecture-specific digests and independent approval for
each change. Never use latest or copy a new digest from an update job.
Keep unverified_arches until operator evidence is available.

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
