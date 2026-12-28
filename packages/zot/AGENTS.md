# Zot

- Use the signed WakeMeOps APT index for both architectures. The repository's
  S3 path serves the same pool as deb.wakemeops.com. Verify the primary key against
  the publisher's install script as text. Never execute the script or bypass GPG.
  The [Zot release](https://github.com/project-zot/zot/releases/tag/v2.1.24)
  publishes binary checksums without detached GPG signatures.
- The [WakeMeOps recipe](https://github.com/upciti/wakemeops/tree/main/blueprints/devops/zot)
  selects the official Linux binaries. Compare its source hashes against the
  upstream checksums when updating. The packaged ELF files have different hashes.
  Keep the original Apache license in `LICENSE` because the single .deb lacks
  its own copyright notice. Check the actual notice on future versions.
- Follow `src/scripts/postinst` and both wizard templates for fresh setup and
  reuse. Validate account names and bcrypt hashes before creating any data.
  Never log credentials or pass passwords as command arguments.
- Keep `src/payload/share/config.json` bound to loopback with htpasswd enabled.
  The service runs in the dedicated `zot/` directory, so the registry and password
  file are relative to it. Preserve existing configuration and account files.
  Handle template changes explicitly for existing shares.
- Check `src/scripts/start-stop-status` for process ownership, serialized lifecycle
  operations and the HTTP 401 readiness check. Do not assume a challenge proves
  login success. Follow the [operator guide](README.md) for device verification.
- Run `make lock PKG=zot` when updating the source, then `make lint`,
  `make validate` and `make build PKG=zot` for both architectures.
