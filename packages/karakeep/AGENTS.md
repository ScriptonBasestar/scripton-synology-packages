# Karakeep

Planned DSM package. Only the bilingual share wizard and package permissions are present.
Read the [manifest contract](../../docs/package-manifest.md) before introducing a build target.

## Distribution

GitHub release verification for [v0.36.0](https://github.com/karakeep-app/karakeep/releases/tag/v0.36.0) identified [source commit](https://github.com/karakeep-app/karakeep/tree/99bd9915f9c7fb946142244ef2562e68434a9024). The release had no attached assets. This evidence does not verify an archive, an image or a runnable package.

## Installation and recovery requirements

- Follow `docker/root/etc/s6-overlay/s6-rc.d/` for database migration, web and worker sequencing. Verify the Node runtime and all three components. Prevent public signup before the first administrator is provisioned. Check `apps/web/server/auth.ts` because disabling signups can also block first enrollment.
- Keep `DATA_DIR/db.db`, `DATA_DIR/assets` and `NEXTAUTH_SECRET` consistent across web and worker restarts. Configure `NEXTAUTH_URL` for the intended origin. Never regenerate secrets during reuse.
- See `docs/docs/02-installation/07-minimal-install.md`. Without Meilisearch, hide search. Without Chrome, allow ordinary HTTP crawling but do not promise screenshots or JavaScript rendering. AI tagging requires a provider.

Keep new installs and explicit reuse separate. Reject partial state without changing it.
Keep both architectures unverified until installation on real hardware.
