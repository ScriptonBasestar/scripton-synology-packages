# SPK 빌드와 기여

NAS에 패키지를 설치하려면 [설치 가이드](../README.md)를 참고하세요.
소스에서 SPK를 만들 때는 저장소 루트에서 작업합니다.

요구 사항: [uv](https://docs.astral.sh/uv/), `gpg`(lock 시 서명 검증), `shellcheck`(lint).

```sh
make update-products                    # 제품·포트 변경 후 README 표 갱신
make product-table                      # 빌드 가능한 채널별 사용 안내와 기본 포트 출력
make lint                               # ruff + shellcheck
make validate                           # 매니페스트·템플릿·lock 정합성 검사 (네트워크 없음)
make build PKG=forgejo                  # 모든 채널·아키텍처 SPK → dist/
make build PKG=forgejo CHANNEL=lts ARCH=aarch64
make build PKG=postgresql
make build PKG=valkey
```

## 잠금 파일 기준의 장기 보관

`spkbuild prefetch`는 현재 매니페스트가 요구하는 모든 채널과 런타임을 순회한다. 각 파일을 잠금 파일의 SHA-256과 대조한 후 보관한다. 기존 빌드 캐시에서 가져올 때도 같은 조건을 적용한다. 서명 검증과 잠금 파일 갱신은 기존 `lock` 절차에서만 수행한다. `lock`에서 새로 검증한 파일도 즉시 보관한다. 변경 없는 기존 항목까지 채우려면 `prefetch`를 실행한다.

```sh
uv run --frozen spkbuild prefetch
uv run --frozen spkbuild prefetch --offline --arch x86_64 forgejo postgresql valkey
uv run --frozen spkbuild build forgejo --arch x86_64 --offline
```

- 기본 위치는 `$XDG_DATA_HOME/spkbuild/objects`이며 XDG 설정이 없으면 `~/.local/share/spkbuild/objects`다. 별도 디스크에 보관하려면 `SPKBUILD_ARCHIVE`를 쓰기 가능한 절대 경로로 지정한다. 신뢰하는 사용자만 쓸 수 있게 한다.
- 파일은 `sha256/<해시>/<원본 파일명>`에 저장한다. 별도 작업 트리와 이후 빌드가 재사용하며 매번 해시를 대조한다. `make clean`은 기본 보관소를 지우지 않는다. 이전 잠금 파일로 재빌드하려면 해당 객체도 보존해야 한다. 보관소와 잠금 파일을 함께 백업한다.
- 기존 `build/cache`는 자동으로 참조한다. 다른 체크아웃의 파일은 `prefetch --from-cache` 뒤에 그 체크아웃의 `build/cache` 경로를 지정해 가져온다. 원본은 변경하지 않는다.
- `--offline`은 패키지 원본 다운로드를 금지한다. 누락 또는 손상된 파일을 복구할 수 없으면 실패한다. `prefetch`와 `build`에 일괄 적용하려면 `SPKBUILD_OFFLINE=1`을 사용한다. uv 환경과 컨테이너 이미지는 별도로 준비해야 한다.
- Linux CI는 전체 빌드와 x86_64 연동 검사의 캐시 키를 구분한다. 준비 단계에서 데이터를 검증하고 빌드 전에 Actions 캐시 저장을 요청한다. 호스팅 캐시는 만료될 수 있고 로컬 보관소가 자동으로 업로드되지 않는다. 첫 실행에는 원본 서버에 접근할 수 있어야 한다.

## 잠금 파일 갱신

업스트림 버전이나 동봉 패키지를 변경할 때는 다음 절차로 잠금 파일을 갱신합니다. 잠금 파일을 직접 편집하지 마세요.

```sh
make lock PKG=forgejo                   # 버전 변경 후: 업스트림 다운로드·서명 검증·해시 고정
make lock PKG=postgresql REFRESH=1      # apt 방식: 동봉 패키지를 최신으로 다시 선택
```

## 서명된 소스 입력 확인

`uv run --frozen spkbuild source-lock victorialogs --inspect`는 Git과 GPG를 사용해
[VictoriaLogs의 소스 설정](../packages/victorialogs/source.toml)을 온라인으로 확인합니다.
임시 저장소에 태그를 가져와 객체 무결성, 태그 이름, 태그·커밋·트리 ID와 두 서명의
주 키 지문을 대조합니다. 소스는 체크아웃하거나 실행하지 않습니다. 결과 JSON에서
`written_or_matched=false`는 잠금 파일을 쓰지 않은 조회 결과를 뜻합니다.

`observed_primary`는 서명에서 관찰한 지문입니다. 릴리스 권한을 증명하지 않습니다.
공식 릴리스 키의 권한 근거가 확인되지 않은 현재 상태에서 `--inspect`를 생략하면
잠금을 거부합니다. 기존 `make lock`은 이 경로를 호출하지 않습니다.

### 잠금에 필요한 입력

- 새 버전은 태그·커밋·트리 ID를 검토하고 조회 결과의 `snapshot_sha256`을 대조합니다.
  처음 해시를 조사할 때만 이 필드를 생략할 수 있습니다.
- 배포자가 서명 권한을 부여한 키를 독립적으로 확인한 뒤 검토자가 `[authority]`의
  `release_primary`와 `reference`에 주 키 지문과 근거 URL을 등록합니다. 도구는
  지문 일치와 키 다운로드 주소와 다른 HTTPS 근거 주소를 검사합니다.
  근거의 내용과 독립성은 사람이 검토해야 합니다.
- `[platforms]`에 Linux 아키텍처별 공식 Go 이미지 다이제스트를 고정합니다.
  각 `[builders.<아키텍처>]`에 출처, 이미지 ID, Go와 GCC 버전, 보관본 SHA-256을 기록합니다.
  잠금 시에는 보관본 해시를 대조합니다.

`spkbuild source-lock victorialogs`는 위 조건이 충족되면 보관소에
`sha256/<해시>/source.gitobjects`와 같은 폴더의 공개 키 `signer.gpg`를 저장하고 패키지의 `source-locks/<태그>.json`에
입력을 기록합니다. 보관소는 기존 `SPKBUILD_ARCHIVE` 설정을 따릅니다.
소스 보관본은 태그·커밋과 해당 트리 전체의 중복 없는 객체 ID를 정렬해
`git cat-file --batch`로 출력한 바이트입니다. 부모 커밋 이력은 제외합니다.
심볼릭 링크, 서브모듈과 Git LFS 포인터는 지원하지 않습니다.

같은 태그의 잠금 파일은 바이트가 같을 때만 재사용합니다. `make validate`는 오프라인으로
소스 설정과 현재 태그의 기존 잠금 파일을 검사합니다.

### VictoriaLogs 격리 빌드

두 명령 모두 기본으로 x86_64와 aarch64를 처리합니다. 한 대상만 지정하려면
`--arch x86_64` 또는 `--arch aarch64`를 덧붙입니다.

1. `uv run --frozen spkbuild source-builder victorialogs`는 로컬 Docker의 고정 이미지를
   조회하고 Go 1.27.5와 GCC 14.2.0, 대상 아키텍처를 확인합니다. 보관소의
   `sha256/<해시>/builder.tar`를 검사하거나 이미지에서 내보냅니다. 다시 내보낸 파일도
   기존 해시와 일치해야 하므로 원본 보관 파일을 보존합니다. Docker는 로컬 Unix 소켓
   (`DOCKER_HOST`, 기본 `unix:///var/run/docker.sock`)을 사용하며 이미지를 자동으로
   다운로드하거나 가져오지 않습니다.
2. 서명 권한 확인과 소스 잠금이 끝나면 `uv run --frozen spkbuild source-build victorialogs`로
   보관한 객체와 공개 키에서 서명과 잠금 내용을 다시 검증합니다. 빌더 보관본과
   고정 이미지가 모두 필요합니다. 네트워크와 호스트 디렉터리 연결 없이 읽기 전용
   컨테이너에서 일반 사용자로 동봉된 의존성을 빌드합니다. 각 컨테이너는 CPU 4개,
   메모리 6 GiB, 임시 작업 공간 4 GiB로 제한합니다.
3. 대상별로 새 컨테이너 두 개에서 얻은 ELF의 아키텍처와 동적 라이브러리 의존성 유무를
   검사합니다. 모든 요청 대상에서 각각 두 SHA-256이 같아야
   `build/source/victorialogs/<태그>/<아키텍처>/<해시>/victoria-logs`에 저장합니다.
   이 단계는 SPK를 만들거나 DSM에서 실행하지 않습니다.

## 계획 중인 패키지 조회

`make candidates`는 [패키지 인덱스](../package-index.yaml)에서 계획 중인 제품의 배포처와 구현을 막는 조건을 읽습니다.
`PKG=memos`처럼 이름을 지정하면 한 제품만 표시합니다. `make validate`도 배포처 형식을 오프라인으로 검사합니다.

`make candidates REFRESH=1`은 최신 정식 릴리스의 첨부 파일명에서 Linux 아키텍처와
서명 파일 후보를 찾습니다. 변경 잠금(immutable) 표시와 서명 파일의 존재만으로는
바이너리의 출처를 검증할 수 없습니다. Audiobookshelf는 GPG로 apt 색인의 서명을
확인하고 아키텍처별 버전을 표시합니다. 바이너리를 받거나 인덱스와 lock 파일을 수정하지 않습니다.

JSON 출력은 `uv run --frozen spkbuild candidates --refresh --json`으로 확인합니다.
일부 조회가 실패하면 해당 항목에 `error`를 기록하고 나머지 결과를 모두 출력한 뒤 종료 코드 1을 반환합니다.

### 대체 배포처 확인 기록 (2026-12-28)

계획 중인 10개 제품의 인덱스 이름을 소문자로 바꿔 서명된 Debian sid `main`과
WakeMeOps stable의 `desktop`, `dev`, `devops`, `secops`, `terminal`에서 조회했다.
amd64와 arm64 모두 같은 이름의 패키지는 없었다. 이름이 다른 패키지까지 배제하는 결과는 아니다.
키와 저장소 설정은 [Gatus](../packages/gatus/package.toml)와 [당시 WakeMeOps 설정](https://github.com/ScriptonBasestar/scripton-synology-packages/blob/ba3eaef5ce9c986605f154d2b18720c867e59c63/packages/zot/package.toml)을 사용했다.
새 배포물이 나오면 [제품별 인덱스](../package-index.yaml)의 차단 사유와 제품별 검증 기록을 함께 갱신한다.

## 구현 자료

- [빌드 구조와 검증](architecture.md) · [패키지 매니페스트와 소스 트리](package-manifest.md)
- [설치와 운영 모범 가이드](package-manager-ui.md) · [설치 마법사](package-wizard.md) · [관리 화면 구현](package-manager-screen.md)
- [릴리스와 업스트림 갱신](release.md)

변경한 패키지는 해당 채널과 아키텍처로 다시 빌드하세요. 정적 검사와 실제 DSM에서 확인한 결과는 구분해서 기록하세요.

## 공개 전 점검

커밋할 파일을 스테이징하고 `make public-check`로 Git 인덱스를 검사한다. CI도 체크아웃한 스냅샷에 같은 검사를 실행한다. 공개 범위를 바꾸기 전에는 브랜치와 태그를 모두 가져온 전체 복제본에서 `make public-history`로 로컬 참조가 가리키는 커밋과 파일을 확인한다. 얕은 복제본에서는 이력 검사를 중단한다.

검사는 개인 홈 경로, 내부 URL 일부, 인증 정보가 포함된 URL, 알려진 토큰 형식, 개인 키 헤더와 민감한 파일명을 찾는다. 출력에는 일치한 값 대신 객체 ID와 검사 종류를 표시한다. 해당 객체를 비공개로 검토하고 실제 자격 증명이면 공개를 중단하고 교체한다. 현재 파일에서 지워도 과거 커밋에는 남을 수 있다.

검사 대상 밖인 미추적 파일, 원격에만 있는 참조, 압축 파일 내부, 릴리스 첨부물, 로그와 화면 캡처도 따로 확인한다. 사용자 예시에는 가상 주소와 임의의 값을 사용한다. 오류 제보에는 설정 원문 대신 재현 절차와 민감한 값을 지운 증상만 포함한다.

## PostgreSQL 통합 검증

CI와 별도 Linux x86_64 실행기는 저장소 루트에서 `make pg-integration`을 사용한다. 일반 사용자 계정과 로컬 rootless Podman, Bash, uv, sha256sum이 필요하다. 빌드와 고정 이미지 준비에는 네트워크가 필요하다. 같은 체크아웃에서 동일 아키텍처 빌드를 동시에 실행하지 않는다.

매 실행마다 빈 디렉터리에 잠금 파일 기준으로 x86_64 SPK를 빌드하고 SHA-256을 출력한다. 기존 dist 파일은 사용하지 않는다. 컨테이너에는 빌드 결과와 검사 코드, 임시 사용자 정보 및 Python 실행 경로만 읽기 전용으로 연결한다. 외부 네트워크를 차단하고 임시 데이터로 이관과 복원 후 SQL 결과를 확인한다. 실패하면 최초 오류를 확인한다. 이 검증으로 DSM 패키지 센터 설치나 ARM 장비 호환성을 판정할 수 없다.

### 통합 검사 범위

develop push는 lint, validate, public-check와 프레임워크 검사를 실행한다. PR은 변경된 패키지와 이를 사용하는 패키지를 찾고, 연동에 필요한 패키지를 추가한다. 공통 빌더 변경과 분류할 수 없는 경로는 전체 검사 대상이다. docs, pages 및 루트 안내 문서만 바뀌면 SPK 빌드를 생략한다. 수동 CI의 기본값은 전체 검사다. `stack_only`를 선택하면 Linux 연동용 x86_64 패키지만 준비한다.

`uv run --frozen spkbuild impact`는 전체 계획을 JSON으로 출력한다. `--base`에는 비교할 커밋의 40자리 ID를 지정한다. Git 비교 범위는 해당 커밋부터 HEAD까지이며 미커밋 변경은 포함하지 않는다.

각 패키지의 `tests.toml`은 실행 파일과 상태 확인 경로, 설치·재사용·업그레이드·백업·복원 요구사항을 선언한다. `archive` 그룹은 두 아키텍처의 SPK를 생성한 뒤 `make package-check`로 검사할 수 있다. `stack` 그룹은 아래 Linux 연동 검사를 사용한다. `[upgrade.from]`은 같은 메이저에서 더 이른 버전의 고정 검사 기준이다. 실제 배포 파일 보유 여부는 별도로 확인한다. 요구사항을 선언하는 것만으로 실기 검증을 통과하지 않는다.

`make stack-integration`은 위 PostgreSQL 검사와 별도 컨테이너의 Forgejo LTS·Stable, PostgreSQL, Valkey 연동을 실행한다. Linux x86_64 전용이며 DSM 패키지 센터 설치, 앱별 사용자 권한, 재부팅과 실제 장비 복구는 별도로 확인한다.
