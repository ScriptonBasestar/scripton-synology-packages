# SPK 빌드와 기여

NAS에 패키지를 설치하려면 [설치 가이드](../README.md)를 참고하세요.
소스에서 SPK를 만들 때는 저장소 루트에서 작업합니다.

요구 사항: [uv](https://docs.astral.sh/uv/), `gpg`(lock 시 서명 검증), `shellcheck`(lint).

```sh
make lint                               # ruff + shellcheck
make validate                           # 매니페스트·템플릿·lock 정합성 검사 (네트워크 없음)
make build PKG=forgejo                  # 모든 채널·아키텍처 SPK → dist/
make build PKG=forgejo CHANNEL=lts ARCH=aarch64
make build PKG=postgresql
make build PKG=valkey
```

업스트림 버전이나 동봉 패키지를 변경할 때는 다음 절차로 잠금 파일을 갱신합니다. 잠금 파일을 직접 편집하지 마세요.

```sh
make lock PKG=forgejo                   # 버전 변경 후: 업스트림 다운로드·서명 검증·해시 고정
make lock PKG=postgresql REFRESH=1      # apt 방식: 동봉 패키지를 최신으로 다시 선택
```

## 계획 중인 패키지 조회

`make candidates`는 [패키지 인덱스](../package-index.yaml)에서 계획 중인 제품의 배포처와 구현을 막는 조건을 읽습니다.
`PKG=memos`처럼 이름을 지정하면 한 제품만 표시합니다. `make validate`도 배포처 형식을 오프라인으로 검사합니다.

`make candidates REFRESH=1`은 최신 정식 릴리스의 첨부 파일명에서 Linux 아키텍처와
서명 파일 후보를 찾습니다. 변경 잠금(immutable) 표시와 서명 파일의 존재만으로는
바이너리의 출처를 검증할 수 없습니다. Audiobookshelf는 GPG로 apt 색인의 서명을
확인하고 아키텍처별 버전을 표시합니다. 바이너리를 받거나 인덱스와 lock 파일을 수정하지 않습니다.

JSON 출력은 `uv run --frozen spkbuild candidates --refresh --json`으로 확인합니다.
일부 조회가 실패하면 해당 항목에 `error`를 기록하고 나머지 결과를 모두 출력한 뒤 종료 코드 1을 반환합니다.

## 구현 자료

- [빌드 구조와 검증](architecture.md) · [패키지 매니페스트와 소스 트리](package-manifest.md)
- [관리 화면 설계](package-manager-ui.md) · [설치 마법사](package-wizard.md) · [관리 화면 구현](package-manager-screen.md)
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

develop push에는 lint, validate, public-check를 실행한다. PR과 수동 CI에서는 빌드를 추가하고 `make package-check`로 ntfy, Gatus, Grafana, VictoriaMetrics, Zot, Kopia, Miniflux의 두 아키텍처 SPK와 설치 마법사를 대조한다. 이 검사는 설치 후 서비스 기동을 확인하지 않는다.

`make stack-integration`은 위 PostgreSQL 검사와 별도 컨테이너의 Forgejo LTS·Stable, PostgreSQL, Valkey 연동을 실행한다. Linux x86_64 전용이며 DSM 패키지 센터 설치, 앱별 사용자 권한, 재부팅과 실제 장비 복구는 별도로 확인한다.
