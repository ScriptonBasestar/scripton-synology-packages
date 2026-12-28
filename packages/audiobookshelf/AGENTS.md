# Audiobookshelf

This is a planned package. The account, share and wizard templates do not install a service.
Read the [apt manifest contract](../../docs/package-manifest.md) before adding a build target.

## Distribution evidence

The [official Debian instructions](https://www.audiobookshelf.org/docs/documentation/install/linux/linux-install-deb/)
point to a [flat repository](https://advplyr.github.io/audiobookshelf-ppa/audiobookshelf.list).
Use the repository root, `flat = true`, `suites = ["stable"]` and no component.
On 2026-12-28, the [Release](https://advplyr.github.io/audiobookshelf-ppa/Release)
verified with primary fingerprint `2A66FC9BBA2B1B660B23377EACCE5827FEB85B22`
from the [publisher key](https://advplyr.github.io/audiobookshelf-ppa/KEY.gpg).
Confirm the fingerprint independently before adopting a permanent pin.
The signed index offered amd64 only. Require a verified aarch64 source as well.
Use the lock generator for actual pins.

## Runtime boundaries

- Inspection of the verified 3.0.1 amd64 package found the executable at
  `usr/share/audiobookshelf/audiobookshelf`, with GLIBC symbols up to 2.28.
  Check libstdc++, libgcc and the other ELF requirements against DSM on both arches.
  Preserve the sibling client-react tree and set REACT_CLIENT_PATH to its installed path.
  Replace systemd paths with DSM package paths. Verify FFmpeg and FFprobe separately.
- Keep the database on the local application share. Do not grant write access to the media
  library. Validate the initial administrator setup offline before opening a listener.
  Reject incomplete state and preserve existing users, metadata and progress on reinstall.
- Before shipping, resume playback after a restart with a read-only library and check that
  media hashes are unchanged. Record hardware verification separately for each architecture.
