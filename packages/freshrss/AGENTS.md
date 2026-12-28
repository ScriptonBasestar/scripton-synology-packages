# FreshRSS

Planned DSM package. Only the bilingual share wizard and package permissions are present.
Read the [manifest contract](../../docs/package-manifest.md) before introducing a build target.

## Distribution

GitHub release verification for [1.31.1](https://github.com/FreshRSS/FreshRSS/releases/tag/1.31.1) identified [source commit](https://github.com/FreshRSS/FreshRSS/tree/598b6b66ce5a75003022bb40e20f8c3c249dd6bb). The release had no attached assets. This evidence does not verify an archive, an image or a runnable package.

## Installation and recovery requirements

- Check `composer.json` for PHP >=8.2 and required extensions including PDO SQLite, GMP, intl and mbstring. Verify the web and CLI environments separately. Expose only `p/` through a production web server. Keep the application tree read-only.
- Set the same private `DATA_PATH` in the web, CLI and refresh environments. Inspect `constants.php` for the `applied_migrations.txt` marker and users directory. Require an intact database and admin in addition to the marker.
- Run `cli/prepare.php`, `cli/do-install.php` and `cli/create-user.php` offline before enabling HTTP. Use a private temporary password file with `--password-file`, remove it on every exit and disable anonymous access, anonymous refresh and in-app updates. Never repeat setup on reuse.

Keep new installs and explicit reuse separate. Reject partial state without changing it.
Keep both architectures unverified until installation on real hardware.
