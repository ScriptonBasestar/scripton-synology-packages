# Agent guide: scripton-synology-packages

Builds Synology DSM 7 `.spk` packages by repackaging signed upstream static binaries.
Human docs are Korean (`README.md`, `docs/`); agent-facing text is English.

## Entry points

- `make lint` — ruff (Python) + `shellcheck -s sh` (package scripts); CI pins ShellCheck 0.11.0 via `.github/scripts/install-shellcheck.sh`, keep local on the same version
- `make validate` — offline static validation of manifests, templates, JSON, ids/ports, lock files
- `make lock PKG=<name>` — network: download, GPG-verify against the pinned primary fingerprint, write `upstream.lock.json`
- `make build PKG=<name> [CHANNEL=] [ARCH=]` — offline after lock; output in `dist/`
- `uv run --frozen spkbuild update [--apply]` — network: find newer upstream releases; `--apply` bumps same-major versions only
- `.github/workflows/`: `ci.yml` (PR), `release.yml` (push to master → one release per unreleased channel, then redeploys the Package Center source to GitHub Pages via `spkbuild catalog`), `upstream-update.yml` (daily bot PR/issue); scripts in `.github/scripts/` (bash, linted by `make lint`). Details: `docs/release.md`.
- No automated test suite exists.

## Rules

- Python runs only through `uv` (`uv run --frozen ...`); the tool uses the stdlib only, so keep it dependency-free.
- Never edit `upstream.lock.json` by hand; regenerate it with `make lock`. Never weaken signature verification.
- Package scripts are POSIX `sh` (DSM busybox/ash), run as the package user, and must fail visibly with a clear message.
- Data belongs in the wizard-selected shared folder, one per package, defaulting to the package id (`@PKG_ID@`); never share one folder across packages. `var/` holds only pid and console log. Never overwrite an existing `app.ini`.
- Never ship an unlocked web installer (`INSTALL_LOCK = false`) or `port_forward="yes"`; first-install secrets and the admin account are created by `postinst`.
- Package ids and ports must stay unique across the repository (`make validate` enforces it).
- Bump `revision` for packaging-only changes; reset it to 1 when the upstream `version` changes. Released tags are never rebuilt, so an unbumped packaging change never ships.
- Never auto-apply a new upstream major; `track` only decides whether it is reported.
- Layout and contracts: `docs/architecture.md`, `docs/package-manifest.md`.
