# Vaultwarden

Planned DSM package. Only the bilingual share wizard and package permissions are present.
Read the [manifest contract](../../docs/package-manifest.md) before introducing a build target.

## Distribution

GitHub release verification for [1.38.0](https://github.com/dani-garcia/vaultwarden/releases/tag/1.38.0) identified annotated tag object `21317b2c487bb85ac3b59ea4df3f78a53b8853c5`, pointing to [source commit](https://github.com/dani-garcia/vaultwarden/tree/d9c15a57f626348db121e48341e2a4c6b56b5547). The release had no attached assets. This evidence does not verify an archive, an image or a runnable package.

## Installation and recovery requirements

- Verify both the server and matching web vault for each architecture. The [upstream image guidance](https://github.com/dani-garcia/vaultwarden/wiki/Pre-built-binaries) describes extracting binaries from an image. The release proof does not authenticate an OCI image or establish DSM loader compatibility.
- See `.env.template`. Preserve the entire private `DATA_FOLDER`, including SQLite, RSA keys, attachments, sends and `config.json`. Check persisted overrides before relying on environment defaults. Keep `WEB_VAULT_FOLDER` separate and read-only.
- Disable signups and invitations, including any enabled SSO registration route. `ADMIN_TOKEN` is for the management interface. Do not expose HTTP until a supported private enrollment flow exists. Never request the user's master password in the DSM wizard.

Keep new installs and explicit reuse separate. Reject partial state without changing it.
Keep both architectures unverified until installation on real hardware.
