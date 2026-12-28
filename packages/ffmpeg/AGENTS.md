# FFmpeg

- Keep this a stateless CLI with no shared folder, port, daemon or wizard.
  Consumers declare `scripton-ffmpeg` in `install_dep_packages` and use the two
  executable wrappers documented in [README.md](README.md). Never elevate the
  caller, change media permissions or modify DSM's own tools or search paths.
- Use the signed Debian Bookworm indexes. The default Debian build's license
  is described in its packaged copyright notice. Check the notice and sources
  on updates. Keep the per-package notices and GCC documentation links intact.
- Keep both architectures unverified until the respective DSM checks. Run
  `make lock PKG=ffmpeg` when inputs change, then lint, validate, build both
  architectures and inspect them with
  `uv run --frozen python .github/scripts/package-ci.py dist ffmpeg`.
- Verify both commands under a consuming package account with a read-only input,
  a distinct writable output and a denied input. Check playback and teardown
  before recording device support. Static ELF checks cannot establish codec support.
