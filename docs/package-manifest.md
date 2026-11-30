# 패키지 매니페스트와 소스 트리

`packages/<name>/package.toml` 하나와 `src/` 트리가 패키지 하나를 정의한다.
로더(`src/spkbuild/manifest.py`)는 엄격하다. 모르는 키, 형식이 틀린 값, 누락된 필수 키는 모두 오류다.

## package.toml

```toml
schema = 1

[package]
name = "forgejo"                 # 디렉터리 이름과 같아야 함
description = "..."              # INFO description (영문)
description_krn = "..."          # INFO description_krn (한국어)
maintainer = "ScriptonBasestar"
maintainer_url = "https://..."
support_url = "https://..."
helpurl = "https://..."
license = "GPL-3.0-or-later"
os_min_ver = "7.2-64570"         # DSM 최소 버전 (메이저.마이너-빌드)
arches = ["x86_64", "aarch64"]   # 지원: x86_64, aarch64
install_dep_packages = ["Git"]   # 선택, DSM 패키지 ID

[upstream]
url = "https://.../v{version}/{asset}"   # {version}, {asset} 필수
compression = "xz"                         # xz | none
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
id = "scripton-forgejo"           # 저장소 전체에서 고유, 소문자·숫자·-
displayname = "Forgejo"
version = "17.0.2"                # 업스트림 버전
revision = 1                      # 패키징 개정; SPK 버전 = <version>-<revision>
track = "latest"                  # latest: 새 메이저를 이슈로 알림 | major: 메이저 라인 고정 (LTS)
changelog = "..."
admin_port = "http"               # ports 중 하나; DSM 바로가기 대상
ports = { http = 8630, ssh = 8631 } # 1024–65535, 저장소 전체에서 고유
vars = {}                         # 채널별 추가 템플릿 변수 (대문자); PKG_ID·DISPLAYNAME 등은 기본 제공
```

업스트림 버전을 바꾸면 `revision`을 1로 되돌리고 `make lock PKG=<name>`을 실행한다.
같은 메이저 안의 새 릴리스는 `upstream-update` 워크플로가 이 작업을 PR로 대신 올린다([release.md](release.md)).
패키징만 바꾸면(스크립트, 설정) `revision`을 올린다. DSM은 버전 문자열이 커져야 업그레이드로 인식한다.

## src/ 트리

| 경로 | SPK 내 위치 | 처리 |
| --- | --- | --- |
| `scripts/` | `scripts/` | 템플릿, 0755. `preinst postinst preuninst postuninst preupgrade postupgrade start-stop-status` 필수 |
| `conf/` | `conf/` | 템플릿, 렌더링 결과는 JSON이어야 함 (`privilege`, `resource`) |
| `wizard/` | `WIZARD_UIFILES/` | 템플릿, JSON. 선택. 한국어는 `*_krn` |
| `payload/` | `package.tgz` | 템플릿, 실행 비트 유지 |
| `icons/icon_{16,24,32,48,64,72,256}.png` | `PACKAGE_ICON*.PNG`, `app/images/` | 그대로 복사, 모두 필수 |

자동 생성: `INFO`, `package.tgz`의 `app/config`(DSM 메인 메뉴 바로가기), `app/<id>.sc`(방화벽 포트 정의).

### 빌드 시 템플릿 변수 (`@NAME@`)

`PKG_ID`, `PKG_NAME`, `DISPLAYNAME`, `UPSTREAM_VERSION`, `SPK_VERSION`, `ADMIN_PORT`,
`PORT_<포트이름 대문자>`, 그리고 채널 `vars`. 해석되지 않는 `@NAME@`이 하나라도 있으면 빌드가 실패한다.
NAS에서 정해지는 값(사용자, 경로, 주소)은 설치 스크립트가 직접 채운다. Forgejo는 `%%NAME%%`를 `postinst`가 치환한다.

## 새 패키지 추가 (자체 제품 포함)

1. 제품 저장소 CI가 아키텍처별 **정적 linux 바이너리**와 **분리 GPG 서명**, `.sha256`을 릴리스로 올리게 한다.
2. `packages/<name>/`을 만들고 `package.toml`, `LICENSE`, `src/`를 채운다. Forgejo 패키지를 출발점으로 쓴다.
3. `ports`는 `make list`로 기존 포트를 확인해 겹치지 않게 고른다.
4. `make lock PKG=<name>` → `make validate` → `make lint` → `make build PKG=<name>`.
5. 실제 DSM 장비에 수동 설치해 설치·시작·중지·업그레이드·제거를 확인한다.
