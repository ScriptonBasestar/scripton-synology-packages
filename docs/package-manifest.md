# 패키지 매니페스트와 소스 트리

`packages/<name>/package.toml` 하나와 `src/` 트리가 패키지 하나를 정의한다.
로더(`src/spkbuild/manifest.py`, apt 방식의 `[upstream]`은 `apt_manifest.py`)는 엄격하다.
모르는 키, 형식이 틀린 값, 누락된 필수 키는 모두 오류다.

## package.toml

`[upstream].kind`가 업스트림 방식을 정한다. 나머지 절은 두 방식이 같다.

| `kind` | 업스트림 | 예 |
| --- | --- | --- |
| `release` | 아키텍처마다 검증한 정적 바이너리 하나 | Forgejo |
| `apt` | 서명된 apt 저장소의 `.deb` 묶음 | PostgreSQL |

```toml
schema = 1

[package]
name = "forgejo"                 # 디렉터리 이름과 같아야 함
description = "..."              # INFO description (영문)
description_krn = "..."          # INFO description_krn (한국어)
maintainer = "archmagece"
maintainer_url = "https://github.com/archmagece"
# 게시자가 개발자와 다르면 아래 두 필드를 함께 지정한다. 생략하면 개발자 정보를 사용한다.
distributor = "ScriptonBasestar"
distributor_url = "https://github.com/ScriptonBasestar"
support_url = "https://..."
helpurl = "https://..."
license = "GPL-3.0-or-later"
os_min_ver = "7.2-64570"         # DSM 최소 버전 (메이저.마이너-빌드)
arches = ["x86_64", "aarch64"]   # 지원: x86_64, aarch64
unverified_arches = []           # 선택, arches의 부분집합. 실장비 설치 전인 아키텍처 (릴리스 노트에 표시)
install_dep_packages = ["Git"]   # DSM 패키지 ID, 없으면 []

[upstream]
kind = "release"
url = "https://.../v{version}/{asset}"   # {version}, {asset} 필수
compression = "xz"                         # xz | none | tar.gz
signature_suffix = ".asc"                  # 분리 서명 = url + suffix
checksum_suffix = ".sha256"                # 업스트림 체크섬 = url + suffix
signing_key_fpr = "<40자리 대문자 주 키 지문>"
signing_key_url = "https://..."            # 공개 키 다운로드 위치
install_as = "bin/forgejo"                 # package.tgz 안 경로 (상대 경로)
releases_api = "https://.../releases"      # Gitea/Forgejo/GitHub 호환 릴리스 목록 API
tag_format = "v{version}"                  # 릴리스 태그 → 버전 ({version} 필수)
source_url = "https://.../src/tag/v{version}" # 해당 버전 소스 (릴리스 노트에 링크)

[upstream.assets]
x86_64 = "forgejo-{version}-linux-amd64.xz"
aarch64 = "forgejo-{version}-linux-arm64.xz"

[channels.stable]                 # 채널 1개 = DSM 패키지 1개
id = "scripton-forgejo-stable"           # 저장소 전체에서 고유, 소문자·숫자·-
displayname = "Scripton Forgejo Stable"
version = "17.0.2"                # 업스트림 버전
revision = 1                      # 패키징 개정; SPK 버전 = <version>-<revision>
track = "latest"                  # latest: 새 메이저를 이슈로 알림 | major: 메이저 라인 고정 (LTS)
changelog = "..."
mode = "service"                   # 기본값. 명령행 전용은 "cli", ports = {}, admin_port와 port-config 생략
admin_port = "http"               # 선택. ports 중 하나; DSM 바로가기 대상. 웹 UI가 없으면 생략
ports = { http = 8635, ssh = 8636 } # 1024–65535, 저장소 전체에서 고유
vars = { CHANNEL_DIR = "stable" }                         # 채널별 추가 템플릿 변수 (대문자); PKG_ID·DISPLAYNAME 등은 기본 제공
```

채널에 선택 항목 `package_version`을 지정하면 SPK 버전은 `<package_version>-<revision>`이다.
예를 들어 PostgreSQL은 루트 런타임 `version = "18.7"`과 별도로 `package_version = "0.1.0"`을 사용한다.
업스트림만 변경할 때 독립 버전 채널은 `revision`을 올리고, 그 외 채널은 1로 되돌린다.
잠금 파일 갱신은 `make lock PKG=<name>`으로 한다.
같은 메이저 안의 새 릴리스는 `upstream-update` 워크플로가 이 작업을 PR로 대신 올린다([release.md](release.md)).
패키징만 바꾸면(스크립트, 설정) `revision`을 올린다. DSM은 버전 문자열이 커져야 업그레이드로 인식한다.

### 배포물 검증과 DSM 지원

두 항목은 독립적이다. 빌드 대상의 매니페스트에서 계산한 값과 제품 인덱스의
`verification_grade`, `dsm_support`가 다르면 검증에 실패한다. 기획 단계에는 부여하지 않는다.

- **A**는 GPG 서명과 체크섬, 서명된 apt 색인 또는 GitHub 릴리스 증명을 검증한다.
- **B**는 배포자 서명 미확인 상태에서 사람이 승인한 원본 ZIP 등의 SHA-256을 검증한다.
  [RustFS 예시](../packages/rustfs/package.toml)처럼 `github_release` 대신 `reviewed_github`를
  지정하고 `approved_version`과 `[upstream.approved_sha256]`에 아키텍처별 승인값을 기록한다.
  잠금 생성 시 GitHub 저장소·태그·파일명·URL·게시 해시와 다운로드 해시가 일치해야 한다.
  빌드는 잠금과 승인값을 다시 대조한다. A 실패 시 B로 전환하지 않는다.
  같은 출처의 해시만으로 게시자 신원은 증명되지 않는다.
- **community**는 이 프로젝트가 만든 DSM 패키지다. **official**은 제품 공급자가 해당 DSM
  패키지를 직접 지원한다는 근거를 확인하고 `[package].dsm_support_url`에 HTTPS 링크를 기록한 경우다.
  공식 Linux 바이너리, Synology 인증 여부, 장비별 설치 검증과 구분한다.

### 릴리스 증명과 압축 파일

기본 검증 방식은 GPG 분리 서명과 체크섬이다. GitHub에서 릴리스 증명을 발급하는 제품은
`[upstream]`에 `github_release = "henrygd/beszel"`처럼 저장소를 명시할 수 있다.
이 경우 네 가지 GPG 관련 필드(`signature_suffix`, `checksum_suffix`, `signing_key_fpr`,
`signing_key_url`)를 생략한다. 두 방식을 섞거나 검증 실패 후 다른 방식으로 전환할 수 없다.

- `tag_format`은 `v{version}` 또는 `{version}`이다. 예를 들어
  `url = "https://github.com/henrygd/beszel/releases/download/v{version}/{asset}"`처럼
  저장소와 태그가 일치해야 한다. GitHub 방식에서는 파일명에 버전이 없어도 된다.
- 잠금 생성 시 [GitHub CLI의 릴리스 파일 검증](https://cli.github.com/manual/gh_release_verify-asset)을
  지원하는 인증된 환경이 필요하다. 지정한 저장소와 태그의 증명으로 내려받은 파일을 검증한다.
  빌드에서는 잠금 파일의 SHA-256을 대조한다.
- `compression = "tar.gz"`이면 `archive_member = "beszel"`처럼 최상위 파일명을 지정한다.
  이름이 정확히 일치하는 비어 있지 않은 일반 파일 하나만 읽는다. 링크, 중복, 누락은 오류다.
  다른 항목은 풀지 않으므로 배포에 필요한 라이선스는 별도로 확인한다.

- `compression = "zip"`도 `archive_member`에 최상위 실행 파일 이름을 지정한다.
  저장 또는 Deflate 방식의 암호화되지 않은 일반 파일 하나만 읽는다(1바이트~기본 512 MiB, zip_limit_mib로 최대 1024 MiB까지 지정).
  중복 경로, 절대 경로, 역슬래시, 상위 경로 참조를 포함한 ZIP은 거부한다.
  검증과 잠금 해시는 압축 파일 전체에 적용한다.

## apt 방식의 `[upstream]`

전체 예는 `packages/postgresql/package.toml`에 있다.

```toml
[upstream]
kind = "apt"
host_glibc = "2.36"                  # DSM의 glibc. 이보다 새 버전을 요구하는 ELF는 빌드 실패
host_libs = ["libc.so.6", "..."]     # DSM이 제공하는 soname. 나머지 필요 라이브러리는 payload에 있어야 함
payload = ["usr/lib/*-linux-gnu/*.so*", "..."]   # .deb에서 가져올 경로 패턴 (*는 한 단계, **는 하위 전체)
source_url = "https://.../v{version}/"           # 업스트림 소스 ({version} 필수)

[upstream.arch_map]                  # DSM 아키텍처 → Debian 아키텍처
x86_64 = "amd64"
aarch64 = "arm64"

[upstream.sources.pgdg]              # 저장소 하나. 이름은 아래 select에서 참조
url = "https://apt.postgresql.org/pub/repos/apt"
suites = ["bookworm-pgdg"]
component = "main"
archive_url = "https://apt-archive.postgresql.org/pub/repos/apt/{filename}"
source_page = "https://apt-archive.postgresql.org/pub/repos/apt/{pool_dir}/" # {source} {source_version} {pool_dir}
signing_keys = [{ fpr = "<40자리 주 키 지문>", url = "https://.../key.asc" }]

[upstream.select.versioned]          # 업스트림 버전이 채널 version과 같아야 하는 패키지
source = "pgdg"
packages = ["postgresql-18", "postgresql-client-18"]

[upstream.select.libraries]          # 공유 라이브러리: 나열한 저장소 중 가장 높은 버전
sources = ["debian", "debian-security"]
packages = ["libssl3", "libpq5", "..."]

[upstream.select.libraries.package_sources]  # 선택. 특정 라이브러리만 다른 저장소에서
libpq5 = ["pgdg"]
```

- 별도 라이브러리 패키지가 필요 없으면 `[upstream.select.libraries]`와 하위 표를 생략한다.
  DSM에서 가져올 라이브러리도 없으면 `host_libs = []`로 명시한다. 이 경우에도 ELF 의존성 검사는 수행한다.
- Debian에서 소스를 재포장한 경우에만 `[upstream]`에 `debian_repack = true`를 지정한다.
  채널 비교와 업데이트 탐색 시 업스트림 버전 끝의 `+ds` 또는 `+ds숫자`를 제외한다. 예를 들어
  `1.145.0+ds1-2`는 채널 `1.145.0`과 대응한다. 잠금과 다운그레이드 검사는 Debian 버전 전체를 쓴다.
- 선택하는 패키지는 모두 명시한다. `Depends:`를 따라가지 않는다. 빠진 라이브러리는 빌드의 ELF 검사가 알려 준다.
- 정의한 저장소를 쓰지 않거나, 정의하지 않은 저장소를 참조하면 오류다. 한 패키지를 두 번 선택할 수 없다.
- 기본 형식에서 서명된 색인의 `Filename`은 `pool/` 아래 또는 해당 색인과 같은 `dists/<suite>/<component>/binary-<arch>/` 바로 아래의 .deb 파일을 가리킨다.
- 저장소 루트에 `Release`, `Release.gpg`, `Packages` 색인이 함께 있는 경우에만 해당
  `[upstream.sources.<이름>]`에 `flat = true`를 지정한다. `component`는 생략하고
  `suites`에는 서명된 `Codename` 하나만 쓴다. 예를 들어 `suites = ["stable"]`이다.
  색인은 기본 형식과 같은 압축 형식과 서명·만료·해시 검사를 거친다. 아키텍처는 각 항목에서 확인한다.
  `Filename`은 루트 바로 아래의 `파일명.deb` 또는 `./파일명.deb`만 허용한다.
  `archive_url`의 `{filename}`에는 앞의 `./`를 뺀 이름이 들어간다. `source_page`에는 `{pool_dir}`를 쓸 수 없다.
- `archive_url`은 저장소가 파일을 지운 뒤의 대체 다운로드 위치다. `{sha1}`은 snapshot.debian.org의 `/file/<sha1>` 형식에 쓴다.
  릴리스 경로에는 소스 버전 `{source_version}`과 디렉터리를 제외한 파일명 `{asset}`을 쓸 수 있다.
- `source_page`는 릴리스 노트의 대응 소스 링크다. `{pool_dir}`은 `.deb`가 있던 pool 디렉터리다.
- 단일 `.deb`에 자체 저작권 파일이 없는 경우에만 `[upstream]`의 `license_from_package`에
  해당 Debian 패키지 이름을 지정할 수 있다. 배포 버전의 원본 라이선스를 패키지 루트 `LICENSE`에 두면
  빌드 시 `usr/share/doc/<패키지>/copyright`에도 넣는다. 기존 저작권 파일이나 문서 링크가 있으면 실패한다.
- payload에는 Debian 상대 경로를 그대로 둔다. 심볼릭 링크는 payload 안을 가리키는 상대 링크만 허용하고,
  절대·바깥 링크, 하드 링크, 장치 파일은 거부한다.
- 선택 항목 `exclude_payload`는 payload에서 제외할 Debian 상대 경로 패턴 목록이다. 제외 후에도
  라이선스와 나머지 ELF 의존성을 검사한다.
- 한 SPK에 여러 apt 런타임을 담으려면 `runtime_versions`, `runtime_packages`, `runtime_payload`를
  함께 지정한다. `runtime_versions`는 `15.20` 같은 정확한 버전 목록이다. 패키지 이름과 payload 경로의
  `{major}`는 각 버전의 첫 숫자로 치환한다. 모든 버전과 아키텍처의 `.deb`는 서명된 색인으로 각각 잠근다.
  채널 버전은 기존 payload 루트에 두고 다른 런타임은 `runtimes/<버전>/`에 독립적으로 배치한다.
  `runtime-version`은 루트 런타임 버전이며 `@PG_RUNTIME_VERSIONS@`는 동봉 버전 목록이다.
- 마이너 업데이트 봇은 각 메이저의 새 버전을 목록에 추가하고 기존 버전을 보존한다. `REFRESH=1`도
  같은 메이저의 이전 마이너 잠금은 유지한다. 고정 인스턴스가 쓰는 버전을 삭제하려면 별도 이관이 필요하다.

### 아키텍처별 라이브러리와 검색 경로

`[upstream.select.libraries]`의 `packages`는 공통 목록이다. 선택 항목인
`by_arch`에는 DSM 아키텍처 이름별로 추가할 패키지만 적는다. 아래는 일부 항목의 예다.

```toml
[upstream.select.libraries]
sources = ["debian", "debian-security"]
packages = ["libblas3", "liblapack3", "libpulse0"]

[upstream.select.libraries.by_arch]
x86_64 = ["libmfx1", "libquadmath0"]
```

생략한 아키텍처에는 공통 목록만 적용한다. 공통 항목이 없으면 `packages = []`로 두고
한 아키텍처 이상에 추가 항목을 선언한다. 공통 목록 또는 버전 고정 대상과 중복할 수 없다.
`package_sources`는 추가 항목에도 적용한다. 잠금 생성·검증과 갱신 검사에 같은 목록을 쓴다.

`[upstream]`에 `library_subdirs = ["blas", "lapack", "pulseaudio"]`를 지정하면
기본 경로 `usr/lib/<multiarch>`, `lib/<multiarch>` 뒤에 첫 번째 경로의 직계
하위 디렉터리를 선언 순서대로 추가한다. 각 경로의 파일을 `payload`에도 명시한다.
서비스는 `src/scripts/start-stop-status`에, CLI는 `src/payload/bin/`의 모든 실행 스크립트에
다음 한 줄이 필요하다.
다른 DSM 명령에 영향을 주지 않도록 서비스 전용 서브셸 안에서 사용한다.

```sh
export LD_LIBRARY_PATH="@APT_LIBRARY_PATH@"
```

빌더는 ELF 검사에 사용하는 경로에 `/var/packages/<패키지 ID>/target/`을 붙여
콜론으로 연결한다. 정적 검사는 렌더링된 스크립트에서 위 선언을 확인한다.
다른 실행 진입점에서도 같은 변수를 사용하고 실제 서비스의 환경 상속은 별도로 확인한다.

### FFmpeg와 FFprobe의 Debian 번들 검토

2026-12-28에 두 실행 파일의 ELF 의존성을 조사했다. 분석 목록은
[FFmpeg 매니페스트](../packages/ffmpeg/package.toml)의 공통 패키지와 `by_arch`로 통합했다.
PostgreSQL 매니페스트의 Debian Bookworm 및 보안 저장소 키로 색인을 검증하고,
각 이름의 최신 후보를 Debian 버전 순으로 골라 파일 크기와 SHA-256을 대조했다.
FFmpeg 버전은 `7:5.1.9-0+deb12u1`이다. 이 목록은 패키지별 잠금 파일을 대체하지 않는다.

| 대상 | 검증한 .deb 수 | .deb 합계 | 선택한 일반 파일 합계 |
|---|---:|---:|---:|
| x86_64 | 192 | 97,791,208 B | 276,694,469 B |
| aarch64 | 190 | 86,055,458 B | 230,030,216 B |

`read_debs`로 링크와 저작권 파일을 확인하고 두 실행 파일부터 ELF가 요구하는
공유 라이브러리를 따라갔다. `gcc-12-base`는 GCC 라이브러리의 저작권 링크에 필요하다.
x86_64에만 `libmfx1`과 `libquadmath0`이 추가된다.

**빌더의 기본 경로만으로는 두 아키텍처 모두 검사에 실패한다.**
`usr/lib/<multiarch>/` 아래의 `blas`, `lapack`, `pulseaudio`까지 검색 대상으로
계산했을 때만 `libblas.so.3`, `liblapack.so.3`, `libpulsecommon-16.1.so`가 모두 해소됐다.
이 조건에서 PostgreSQL과 동일한 호스트 라이브러리 및 glibc 2.36 기준으로
`load_problems`가 보고한 오류는 없었다. 공용 패키지는 위의 `by_arch`와
`library_subdirs`를 사용한다. [연동 경로](../packages/ffmpeg/README.md)는 두 도구에 공통이다.
동적 플러그인 로딩, 코덱 동작과 DSM 실행은 확인하지 않았다.

## 검증과 `upstream.lock.json` (schema 2)

lock은 `make lock`이 만든다. 직접 고치지 않는다. 형식은 `artifacts.<version>.<arch>` 아래의 항목 목록이다.

| 필드 | 내용 |
| --- | --- |
| `asset`, `url`, `sha256` | 파일 이름, 다운로드 URL, 고정 해시 |
| `signed_by` | GPG 서명 키 지문(apt는 주 키 지문) 또는 `github:소유자/저장소@태그`. B는 서명 부재를 `unsigned:B:github:소유자/저장소@태그`로 표시 |
| `repository`, `package`, `deb_version` | apt 전용. 저장소 이름, 바이너리 패키지와 버전 |
| `source`, `source_version`, `archive_url` | apt 전용. 소스 패키지와 대체 다운로드 URL |

- `release`: 산출물의 GPG 분리 서명을 고정 키로 확인하고 업스트림 `.sha256`과 대조한다. GitHub 방식은 지정한 릴리스 증명을 검증한다. 항목은 아키텍처당 하나다.
- `apt`: suite의 `Release`를 `Release.gpg`로 검증한다. 고정 키의 유효한 서명이 하나 이상 필요하고,
  잘못되었거나 만료·폐기된 서명이 있으면 거부한다. 고정하지 않은 키의 공동 서명(공개 키 없음)은 무시한다.
  그다음 `Release`의 SHA-256 → `Packages` 색인 → `.deb`의 SHA-256 순서로 확인한다.
- apt lock은 매니페스트를 만족하면 기존 고정을 유지한다. 최신으로 다시 고르려면 `make lock PKG=<name> REFRESH=1`.
- lock보다 낮은 버전이 제공되면 오래되었거나 재전송된 저장소 정보일 수 있어 실패한다. 의도한 경우에만 `ALLOW_DOWNGRADE=1`을 더한다.
  기준이 되는 lock이 없는 최초 고정이나 새로 추가한 패키지는 이 검사로 보호되지 않는다.
- schema 1 lock은 `lock`만 읽어 2로 바꾼다. `validate`와 `build`는 2를 요구한다.

## src/ 트리

| 경로 | SPK 내 위치 | 처리 |
| --- | --- | --- |
| `scripts/` | `scripts/` | 템플릿, 0755. `preinst postinst preuninst postuninst preupgrade postupgrade start-stop-status` 필수 |
| `conf/` | `conf/` | 템플릿, 렌더링 결과는 JSON이어야 함 (`privilege`, `resource`) |
| `wizard/` | `WIZARD_UIFILES/` | 템플릿, JSON. 선택. 한국어는 `*_krn` |
| `payload/` | `package.tgz` | 템플릿, 실행 비트 유지. apt 방식에서는 `.deb`에서 가져온 파일과 합친다(경로가 겹치면 오류) |
| `icons/icon_{16,24,32,48,64,72,256}.png` | `PACKAGE_ICON*.PNG`, `app/images/` | 그대로 복사, 모두 필수 |

자동 생성: `INFO`, `package.tgz`. 다음은 조건부다.

- `app/config`(DSM 메인 메뉴 바로가기)와 `INFO`의 `adminport`: 채널에 `admin_port`가 있을 때만
- `app/<id>.sc`(방화벽 포트 정의): `conf/resource`에 `port-config`를 선언했을 때만

### 빌드 시 템플릿 변수 (`@NAME@`)

`PKG_ID`, `PKG_NAME`, `DISPLAYNAME`, `UPSTREAM_VERSION`, `SPK_VERSION`, `ADMIN_PORT`(`admin_port`가 있을 때),
`MULTIARCH`(`x86_64-linux-gnu` 등), `APT_LIBRARY_PATH`(apt 전용, 기본 런타임 기준), `PORT_<포트이름 대문자>`, 그리고 채널 `vars`.
해석되지 않는 `@NAME@`이 하나라도 있으면 빌드가 실패한다.
NAS에서 정해지는 값(사용자, 경로, 주소)은 설치 스크립트가 직접 채운다. Forgejo는 `%%NAME%%`를 `postinst`가 치환한다.

## 새 패키지 추가 (자체 제품 포함)

1. 업스트림 방식을 고른다.
   - `release`: 제품 저장소 CI가 아키텍처별 **정적 linux 바이너리**와 **분리 GPG 서명**, `.sha256`을 릴리스로 올리거나 GitHub 릴리스 증명을 사용한다. B는 위의 별도 승인 절차를 따른다.
   - `apt`: 서명된 저장소와 주 키 지문을 공식 문서에서 확인한다.
2. `packages/<name>/`을 만들고 `package.toml`, `LICENSE`, `src/`를 채운다. 같은 방식의 기존 패키지를 출발점으로 쓴다.
3. `ports`는 `make list`로 기존 포트를 확인해 겹치지 않게 고른다.
4. `make lock PKG=<name>` → `make validate` → `make lint` → `make build PKG=<name>`.
5. 실제 DSM 장비에 수동 설치해 설치·시작·중지·업그레이드·제거를 확인한다. 확인 전인 아키텍처는 `unverified_arches`에 둔다.

## 설치 의존성과 기능별 조건

기존 `package.install_dep_packages`는 계속 지원한다. 새 형식은 DSM 패키지 ID를 섹션 이름으로 쓴다. 같은 ID를 두 형식에 중복 선언할 수 없다.

```toml
[dependencies.Git]
role = "tool"
required = true
external = true

[dependencies.scripton-postgresql]
role = "database"
required = false
minimum = "0.1.0-6"
feature = "postgres-auto"
client_modes = ["postgres", "postgres-auto"]

[lifecycle]
upgrade = "same-major"
data_schema = 1
config_schema = 1
backup = ["configuration", "data", "repositories", "lfs", "attachments", "database"]
```

- 역할은 `tool`, `service`, `database`, `cache` 중 하나다. 외부 패키지만 `external`을 사용한다. 내부 제공자와 순환 참조를 검사한다.
- 필수 패키지 ID는 INFO에 기록하고 최소 버전은 [DSM PKG_DEPS](https://help.synology.com/developer-guide/synology_package/pkgdeps.html)에 반영한다. 선택 기능은 DSM 설치를 차단하지 않는다. `remote_modes`에는 외부 DB를 허용하는 수동 연결 모드만 지정한다. 해당 설치 경로의 연결 검사와 버전 호환 조건은 유지한다.
- `client_modes`는 설치 시 로컬 PostgreSQL 클라이언트가 필요한 선택지다. Miniflux 직접 연결은 `manual_client_fallback`의 기존 클라이언트도 허용한다. 이 예외로 자동 발급을 허용하지 않는다.
- `upgrade`는 일반 서비스(`service`), 같은 메이저만 허용하는 앱(`same-major`), 클러스터 이관을 별도로 관리하는 패키지(`cluster`)를 구분한다. `data_schema`와 `config_schema`는 패키지 관리 영역의 구조 버전이다. 최초 선언은 각각 1로 두고 기존 파일을 수정하지 않는다. `backup`은 복구에 필요한 자원 목록이며 실제 백업 성공 여부는 별도로 대조한다.

`uv run --frozen spkbuild upgrade-plan forgejo --channel lts --installed 15.0.14-16`으로 같은 채널에서 업데이트 전 확인할 조건을 조회한다. 설치된 데이터와 설정은 읽지 않는다. 설치 당시의 구조 버전을 확인했다면 같은 명령에 `--installed-config-schema 1 --installed-data-schema 1`처럼 두 값을 함께 지정한다. 둘 다 생략하면 `schema_check`는 `unknown`이며 버전이 같아도 구조 호환성은 미확인이다. 두 값이 대상과 일치하면 `matched`를 반환한다. 하나만 지정하거나 선언한 경로에 없는 조합이면 계획 생성을 거부한다.

구조 변경이 있는 패키지는 `[lifecycle]`에 적용 순서대로 `migrations = [{ id = "settings-v2", area = "config" }, { id = "storage-v2", area = "data" }]`처럼 기록한다. 각 단계는 한 영역의 버전을 1 올린다. 목표가 (2, 2)라면 (1, 1)에서 두 단계, (2, 1)에서 두 번째 단계만 남는다. (1, 2)는 차단한다. 이 경로가 있으면 두 입력이 필수다. 중간 SPK가 먼저 필요하면 그 버전에서 다시 계획한다.

`migrate`는 백업이 필요한 읽기 전용 계획이다. 패키지는 단계별로 별도 사본을 변환·검증하고 결과와 구조 버전을 함께 확정해야 한다. 중단 후에는 마지막으로 확정한 두 버전에서 `schema_steps`를 다시 계산한다. 미확정 사본을 입력으로 사용하지 않는다. 빌더는 변환 코드를 실행하거나 운영 파일을 수정하지 않는다.

사전 계획에 중간 단계가 필요하면 `[lifecycle.via]`에 채널별로 같은 메이저의 이전 SPK 버전 목록을 오름차순으로 선언한다. 해당 단계를 거치지 않은 경우 `intermediate`와 남은 버전 목록을 반환한다. 이 목록은 운영자 안내용이며 DSM의 직접 설치를 막으려면 패키지의 preupgrade 검사도 적용해야 한다. 현재 중간 단계를 요구하는 패키지는 없다. 실제 이관은 각 패키지의 스크립트와 관리자 화면에서 검증한다.

## 서비스와 마법사

비밀번호 입력에 `printable_ascii = true`를 지정하면 생성기가 두 언어 모두 공백 없는 ASCII(33~126)만 허용하는 검증식과 오류 안내를 넣는다. 별도 `pattern`과 함께 쓸 수 없다. 기존 데이터 재사용 때는 비워 둘 수 있도록 하고, 새 설치의 필수 여부와 길이·문자 범위는 서버에서 다시 검사한다. Miniflux 수동 DB 비밀번호는 작은따옴표와 역슬래시도 제외하므로 전용 식을 쓴다.

Gatus의 `src/scripts/start-stop-status`를 참고한다. 공통 서비스는 빌드 중 `framework/service/lifecycle.sh`에 준비, 실행, 기동 확인, 시간 초과 처리 코드를 삽입한다. NAS에는 각 SPK가 독립적으로 실행 가능한 스크립트를 포함한다. ntfy처럼 실행 인자를 확인해야 하는 서비스는 준비 단계 앞에 선택 항목 `# spkbuild: identity`를 둔다. 이 코드는 소유자와 실행 파일을 확인한 직후 `check_process` 안에서 실행한다. 다른 프로세스는 3, 검사 오류는 1을 반환한다.

예를 들어 Beszel, Gatus, Grafana, Kopia, ntfy, VictoriaMetrics의 `src/wizard/install.toml`은 한영 문구, 입력 키와 제약을 함께 정의한다. 빌더가 설치용 JSON 두 개를 생성하므로 기존 설치 마법사 파일과 동시에 둘 수 없다. 동적 마법사를 사용하는 패키지는 기존 스크립트를 유지한다.

전용 공유 폴더 하나의 내용을 모두 보존하는 제품은 [공통 제거 안내](package-wizard.md#제거-직전-안내)를 선택할 수 있다. `install.toml`의 첫 `[[steps]]` 앞에 다음처럼 치환 기호 없는 한영 문구를 둔다.

```toml
reinstall = { en = "Select the original share on reinstall.", ko = "재설치할 때 원래 공유 폴더를 선택하세요." }
```

이 항목은 안내 화면만 추가한다. 제거 스크립트의 데이터 처리 방식은 바꾸지 않는다. 자체 `uninstall_uifile*`과 함께 사용할 수 없다.

카탈로그의 `compatibility.json`에서 채널, 아키텍처, DSM 최소 버전, 검증 보류 여부와 의존성 및 이관 정책을 확인할 수 있다. 기존 Package Center용 아키텍처별 인덱스 형식은 유지한다.
