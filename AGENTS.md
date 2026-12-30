# Agent guide: scripton-synology-packages

Builds Synology DSM 7 `.spk` packages by repackaging verified upstream binaries: single static
binaries (`kind = "release"`) or `.deb` sets from signed apt repositories (`kind = "apt"`).
Human docs are Korean (`README.md`, `docs/`); agent-facing text is English.

## Package scope

- From any working directory, read the target `packages/<name>/AGENTS.md` before
  package work. Paths here are repository-relative. Use the local README for operator
  topics. For a new package, add both files and its index entry with the first manifest.
- Use `package-index.yaml` to locate unfamiliar products.
  Keep the catalog in the JSON subset of YAML 1.2 for standard-library validation. Only a local `package.toml`
  identifies a build target. Read IDs, versions, ports and required DSM dependencies
  there. Optional integrations in the index describe implemented work across branches.
- For integration work, check local support first and read only the relevant peer guide
  and interface. For shared changes, identify affected packages and consult their guides.
  Keep unrelated sources and lock files out of context. Run shared checks from the root.

## Entry points

- `make lint` — ruff (Python) + `shellcheck -s sh` (package scripts); CI pins ShellCheck 0.11.0 via `.github/scripts/install-shellcheck.sh`, keep local on the same version
- `make validate` — offline static validation of manifests, templates, JSON, ids/ports, lock files
- `make lock PKG=<name> [REFRESH=1] [ALLOW_DOWNGRADE=1]` — network: download, verify under the declared A or B policy, write `upstream.lock.json`. apt locks keep existing pins unless the manifest selection changed or `REFRESH=1`
- `make build PKG=<name> [CHANNEL=] [ARCH=]` — uses only locked SHA-256s (downloads what is not cached); output in `dist/`
- `uv run --frozen spkbuild update [--apply]` — network: find newer upstream releases and changed apt packages; `--apply` bumps same-major versions, or `revision` for changed bundled packages
- `.github/workflows/`: `ci.yml` (PR), `release.yml` (push to master → one release per unreleased channel, then redeploys the Package Center source to GitHub Pages via `spkbuild catalog`), `upstream-update.yml` (daily bot PR/issue); scripts in `.github/scripts/` (bash, linted by `make lint`). Details: `docs/release.md`.
- Run `make public-check` on staged files and `make public-history` on a full clone before publishing. Keep examples synthetic and reports redacted.
- Linux CI exercises the x86_64 PostgreSQL package with disposable clusters, migration, backup and restore scenarios. Record DSM installation and recovery separately.

## DSM package testing

- Never use a production NAS, its aliases, guests, containers or storage as a test
  runner, target or backend, even for read-only probes.
- Build and verify the SPK. Outside the lab exception below, give the operator the
  architecture, version, checksum and wizard choices. Only the operator installs,
  upgrades, reinstalls or uninstalls through the DSM Package Center GUI. After the
  operator confirms completion, use authorized read-only checks for the installed
  version, service status, ports and application health. Report the failed wizard
  step and a manual recovery action.
- **Disposable lab exception.** The user must explicitly approve one test run on one
  isolated, disposable DSM VM restored for that run. Before any test, verify that
  the physical host and storage are independent of production. Match the restored
  VM's identity in the hypervisor to the guest at the test endpoint before making
  changes. Stop if isolation or identity is uncertain or changes.
- Within that approval, automate installation, upgrade, reinstallation, removal,
  service control and verification by SSH, CLI or API without per-step confirmation.
  Verify the installed version, service status, ports and application health.
  Stop on failure, report the first failed step and do not retry automatically.
  When authorized, shut down the verified VM normally and clean up only the
  approved resources created for that run. Record VM results separately from
  physical device evidence.
- In every environment, leave shared-folder deletion to the operator in DSM
  Control Panel. Never automate it or log secrets.

## Rules

- Python runs only through `uv` (`uv run --frozen ...`); the tool uses the stdlib only, so keep it dependency-free.
- Never edit `upstream.lock.json` by hand; regenerate it with `make lock`. Never weaken A signature verification or retry under B after a failure.
  B requires explicit per-version and per-architecture SHA-256 approval before locking,
  matching GitHub release metadata and bytes, and no automatic updates. DSM support is independent.
  Only declare official support with upstream evidence covering this exact DSM package.
- The manifest is `schema = 1`; the lock file is schema 2.
- apt packages list every `.deb` explicitly (no `Depends:` chasing); the build's ELF gate reports missing libraries. Use `ALLOW_DOWNGRADE=1` only for a deliberate downgrade, never to silence a stale-repository error.
- Package scripts are POSIX `sh` (DSM busybox/ash), run as the package user, and must fail visibly with a clear message.
- Data belongs in the wizard-selected shared folder, one per product. PostgreSQL defaults to `scripton-postgresql`. Forgejo shares `scripton-forgejo` with separate ACLs for `lts/` and `stable/`. Never grant shared-root write or operate on a sibling channel. `var/` holds only pid and console log. Never overwrite existing configuration or data (`app.ini`, a PostgreSQL cluster and its `conf.d`).
- Never ship an unlocked web installer (`INSTALL_LOCK = false`) or `port_forward="yes"`; first-install secrets and the admin account are created by `postinst`.
- Package ids and ports must stay unique across the repository (`make validate` enforces it).
- Bump `revision` for packaging-only changes, including changed bundled `.deb`s; reset it to 1 when the SPK version line changes. When `package_version` is set, upstream-only updates increment the revision. Released tags are never rebuilt, so an unbumped packaging change never ships.
- Never auto-apply a new upstream major; `track` only decides whether it is reported. Keep the PostgreSQL package ID `scripton-postgresql` and its SPK version independent of runtime majors. Add approved majors to the bundled runtime catalog and retain published minor pins. Each instance selects its runtime and tracks or pins a minor. Changing an existing cluster’s major requires explicit migration and cutover. See the [manifest contract](docs/package-manifest.md), [release policy](docs/release.md), and [operator guide](docs/postgresql.md).
- Remove an arch from `unverified_arches` only after the SPK was installed on a real device of that arch.
- Layout and contracts: `docs/architecture.md`, `docs/package-manifest.md`.
- Before designing a DSM package manager UI, changing wizard inputs, or diagnosing launch, authentication or write failures, read [the package UI guide](docs/package-manager-ui.md).
