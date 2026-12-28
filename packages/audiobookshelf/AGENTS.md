# Audiobookshelf

This is a planned package. The installer sources are staged without a build target or public listener.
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

The [v3.0.1 Debian job](https://github.com/audiobookshelf/audiobookshelf/blob/v3.0.1/.github/workflows/debian-package.yml)
publishes only amd64. The [GitHub release](https://github.com/audiobookshelf/audiobookshelf/releases/tag/v3.0.1)
has no attached binaries. The [Docker job](https://github.com/audiobookshelf/audiobookshelf/blob/v3.0.1/.github/workflows/docker-build.yml)
includes linux/arm64, but the [image](https://github.com/audiobookshelf/audiobookshelf/blob/v3.0.1/Dockerfile)
runs Node 24 on Alpine with native dependencies. It cannot supply the Debian lock.
Recheck the signed Packages index for an arm64 entry before preparing a native build.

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

## 3.0.1 amd64 static assessment (2026-12-28)

The signed index matched the 34,586,808-byte Debian archive by size and SHA-256.
The executable requires GLIBCXX through 3.4.21 and CXXABI through 1.3.11.
Using the PostgreSQL manifest's DSM host libraries and glibc 2.36 as a comparison,
`load_problems` reported missing `libgcc_s.so.1` and `libstdc++.so.6`. It reported
no problems after adding the Debian amd64 payload from `libgcc-s1`, `libstdc++6`
and `gcc-12-base` (12.2.0-14+deb12u1), checked against the PostgreSQL 15.19 lock.
This comparison does not establish DSM runtime compatibility. Generate independent
pins for this product. The app archive lacks `usr/share/doc/audiobookshelf/copyright`;
verify the matching upstream license and include it before packaging.
Preserve hidden files under `client-react/.next`.

- [BinaryManager.js](https://github.com/advplyr/audiobookshelf/blob/v3.0.1/server/managers/BinaryManager.js)
  can download missing binaries, including an optional SQLite extension. Neither FFmpeg
  nor FFprobe was present in the archive. Validate both locked executables independently,
  set absolute `FFMPEG_PATH` and `FFPROBE_PATH`, then use `SKIP_BINARIES_CHECK=1` to
  prevent runtime downloads. The flag alone does not verify the executables.
- [Server.js](https://github.com/advplyr/audiobookshelf/blob/v3.0.1/server/Server.js)
  accepts an empty initial password. For a fresh share only, evaluate a private Unix socket
  under a package-owned 0700 directory during postinst. The server chmods the socket to
  0666, so the parent must restrict access before startup. Send the validated wizard
  password in the POST /init body under `newRoot`, without logging it or putting it in
  argv. Require successful initialization and GET /status with `isInit=true` after restart
  before exposing TCP. Never initialize an existing share based on a failed status probe.
  This flow has only been inspected in source.

## Installation boundary

- The catalog requires FFmpeg. When creating the manifest, declare
  `install_dep_packages = ["scripton-ffmpeg"]`. Keep the [CLI contract](../ffmpeg/README.md)
  and the exact service environment in `src/payload/lib/bootstrap.py` in sync. Reuse
  the same FFmpeg paths and disabled downloads at normal startup.
- `src/scripts/postinst` runs the isolated Python helper. Fresh installs use only
  a private socket and write the marker after a second successful startup. Reuse
  requires the database and marker and must never POST to /init. Keep normal TCP
  startup disabled until the saved root is confirmed privately on every start.
- Recheck the HOST socket syntax, status fields and initialization API against the
  exact binary before changing versions. Verify package account ACLs, wizard values,
  FFmpeg execution, failed setup recovery and playback on DSM before release.
