# Agent guide: scripton-synology-packages

Builds Synology DSM 7 `.spk` packages by repackaging signed upstream binaries: single static
binaries (`kind = "release"`) or `.deb` sets from signed apt repositories (`kind = "apt"`).
Human docs are Korean (`README.md`, `docs/`); agent-facing text is English.

## Package scope

- From any working directory, read the target `packages/<name>/AGENTS.md` before
  package work. Paths here are repository-relative. Use the local README for operator
  topics. For a new package, add both files and its index entry with the first manifest.
- Use `package-index.yaml` to locate unfamiliar products. Only a local `package.toml`
  identifies a build target. Read IDs, versions, ports and required DSM dependencies
  there. Optional integrations in the index describe implemented work across branches.
- For integration work, check local support first and read only the relevant peer guide
  and interface. For shared changes, identify affected packages and consult their guides.
  Keep unrelated sources and lock files out of context. Run shared checks from the root.

## Entry points

- `make lint` — ruff (Python) + `shellcheck -s sh` (package scripts); CI pins ShellCheck 0.11.0 via `.github/scripts/install-shellcheck.sh`, keep local on the same version
- `make validate` — offline static validation of manifests, templates, JSON, ids/ports, lock files
- `make lock PKG=<name> [REFRESH=1] [ALLOW_DOWNGRADE=1]` — network: download, GPG-verify against the pinned primary fingerprints, write `upstream.lock.json`. apt locks keep existing pins unless the manifest selection changed or `REFRESH=1`
- `make build PKG=<name> [CHANNEL=] [ARCH=]` — uses only locked SHA-256s (downloads what is not cached); output in `dist/`
- `uv run --frozen spkbuild update [--apply]` — network: find newer upstream releases and changed apt packages; `--apply` bumps same-major versions, or `revision` for changed bundled packages
- `.github/workflows/`: `ci.yml` (PR), `release.yml` (push to master → one release per unreleased channel, then redeploys the Package Center source to GitHub Pages via `spkbuild catalog`), `upstream-update.yml` (daily bot PR/issue); scripts in `.github/scripts/` (bash, linted by `make lint`). Details: `docs/release.md`.
- No automated test suite exists.

## Rules

- Python runs only through `uv` (`uv run --frozen ...`); the tool uses the stdlib only, so keep it dependency-free.
- Never edit `upstream.lock.json` by hand; regenerate it with `make lock`. Never weaken signature verification.
- The manifest is `schema = 1`; the lock file is schema 2.
- apt packages list every `.deb` explicitly (no `Depends:` chasing); the build's ELF gate reports missing libraries. Use `ALLOW_DOWNGRADE=1` only for a deliberate downgrade, never to silence a stale-repository error.
- Package scripts are POSIX `sh` (DSM busybox/ash), run as the package user, and must fail visibly with a clear message.
- Data belongs in the wizard-selected shared folder, one per package, defaulting to the package id (`@PKG_ID@`); never share one folder across packages. `var/` holds only pid and console log. Never overwrite existing configuration or data (`app.ini`, a PostgreSQL cluster and its `conf.d`).
- Never ship an unlocked web installer (`INSTALL_LOCK = false`) or `port_forward="yes"`; first-install secrets and the admin account are created by `postinst`.
- Package ids and ports must stay unique across the repository (`make validate` enforces it).
- Bump `revision` for packaging-only changes, including changed bundled `.deb`s; reset it to 1 when the upstream `version` changes. Released tags are never rebuilt, so an unbumped packaging change never ships.
- Never auto-apply a new upstream major; `track` only decides whether it is reported.
- Remove an arch from `unverified_arches` only after the SPK was installed on a real device of that arch.
- Layout and contracts: `docs/architecture.md`, `docs/package-manifest.md`.
