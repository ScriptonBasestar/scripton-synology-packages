# Readeck

The storage wizard and DSM permissions prepare a planned package. Read the
[manifest contract](../../docs/package-manifest.md) before adding a build target.

## Distribution

- The [Codeberg release 0.23.6](https://codeberg.org/readeck/readeck/releases/tag/0.23.6)
  supplies Linux amd64 and arm64 binaries with .sha256 files. Its published
  assets lack detached OpenPGP signatures. The checksums alone cannot verify
  the publisher's identity.
- On 2026-12-28 the Debian sid main and WakeMeOps stable package lists for both
  architectures had no Readeck entry. Require signed release binaries and a
  pinned primary key or a signed apt source for both architectures before
  creating a manifest or lock.

## Installation

- Use the selected local share's `readeck/` directory as the working directory.
  Write `config.toml` with a fresh random secret, loopback host and port 8662.
  Keep `data/db.sqlite3` and bookmark files together. The [configuration guide](https://readeck.org/en/docs/configuration)
  describes the defaults and SQLite filesystem restrictions.
- Complete the credential wizard and lifecycle scripts together. In fresh
  `postinst`, reject a populated share before provisioning an administrator.
  Use the [user command](https://readeck.org/en/docs/commands) with an environment
  variable reference for the password. Verify administrative access privately
  before marking setup complete. Do not expose an initial registration page.
- For reuse or upgrade require the original configuration, database and data
  directory. Preserve the secret key and never invoke the user update command
  on an existing account. Keep secrets out of logs and arguments.
- With a verified source, run `make lock PKG=readeck`, `make lint`,
  `make validate` and `make build PKG=readeck` for both architectures.
  Keep both unverified until installation on real devices is confirmed.
