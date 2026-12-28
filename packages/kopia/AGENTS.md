# Kopia

- The CLI runs as the DSM package account. Keep the channel non-startable and
  port-free. The installer prepares the dedicated share without connecting to
  a repository or prompting for credentials.
- Trace shared-folder setup from `src/wizard/` to `src/scripts/postinst`.
  `src/payload/bin/kopia-state` resolves the private state directory, and
  `src/payload/bin/kopia` wraps the upstream program in `usr/bin/kopia`.
  Keep repository credentials interactive and separate backup data from sources.
- Verify the [official signing key](https://kopia.io/docs/installation/) and
  the signed stable apt indexes for both architectures. Check the upstream
  license, executable path and ELF dependencies when updating.
- Run `make lock PKG=kopia`, `make validate`, `make lint` and
  `make build PKG=kopia` after changing upstream inputs. Keep both arches
  unverified until installation on the corresponding devices is confirmed.
  Use the [operator guide](README.md) for backup and recovery.
