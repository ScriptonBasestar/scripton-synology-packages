# Forgejo 패키지

## 채널

| 채널 | 패키지 ID | 버전 | HTTP | SSH | 기본 공유 폴더 |
| --- | --- | --- | --- | --- | --- |
| stable | `scripton-forgejo` | 17.0.2 | 8630 | 8631 | `forgejo` |
| LTS | `scripton-forgejo-lts` | 15.0.12 | 8635 | 8636 | `forgejo-lts` |

두 패키지는 서로 독립이라 같은 NAS에 같이 설치할 수 있다. 한 패키지 안에서는 같은 메이저(채널)
안의 업데이트만 일어난다. LTS에서 stable로 옮기려면 백업 뒤 stable 패키지를 새로 설치하고 데이터를 이전한다.

## 런타임 구성

- 실행 사용자: 패키지 전용 사용자 `scripton-forgejo`, `scripton-forgejo-lts` (root 아님)
- 실행: `forgejo web --config <share>/custom/conf/app.ini --work-path <share>`
- git: Synology **Git Server** 패키지가 제공 (`/var/packages/Git/target/bin`을 PATH에 둔다)
- SSH: DSM의 sshd가 22번을 쓰므로 Forgejo 내장 SSH 서버를 채널 SSH 포트에서 돌린다
- DB: SQLite (`<share>/data/forgejo.db`)
- 방화벽: DSM 방화벽 규칙에 "Forgejo (HTTP, SSH)" 항목으로 두 포트가 등록된다

## 공유 폴더 구조

```
<share>/
  custom/conf/app.ini    최초 설치 때 생성, 이후 관리자 소유 (재설치·업그레이드 시 덮어쓰지 않음)
  data/forgejo.db        SQLite DB
  data/lfs/              LFS 객체
  repositories/          Git 저장소
  log/                   Forgejo 로그
```

`/var/packages/<id>/var/forgejo-console.log`에는 표준 출력·오류가 쌓인다(패키지 센터 "로그" 버튼).

## 최초 설정

`app.ini`는 `INSTALL_LOCK = false`로 생성된다. 첫 접속 때 Forgejo 웹 설치 화면에서 DB(이미 SQLite로 채워짐),
도메인·URL, **관리자 계정**을 확인하고 설치를 누르면 비밀 키가 생성되고 설치가 잠긴다.
`postinst`는 LAN 주소를 `ip route get 1`로 추정해 `DOMAIN`/`ROOT_URL`에 넣는다. 역방향 프록시나 도메인을 쓰면 이 화면이나 `app.ini`에서 고친다.

## 백업

공유 폴더 하나만 백업하면 된다(Hyper Backup 등). 일관된 사본이 필요하면 패키지를 중지한 뒤 백업하거나
`forgejo dump`를 사용한다.

## 업스트림 버전 올리기

1. `package.toml`에서 채널 `version`을 바꾸고 `revision = 1`, `changelog` 갱신
2. `make lock PKG=forgejo` (GPG 서명 검증 포함) → `make validate` → `make build PKG=forgejo`
3. 메이저 업그레이드는 Forgejo 릴리스 노트의 마이그레이션 주의 사항을 확인한다

## 검증 상태

| 항목 | 상태 |
| --- | --- |
| 업스트림 산출물 GPG 서명(주 키 `EB114F5E…5923710`) 및 `.sha256` 일치 | 검증됨 (`make lock`) |
| 매니페스트·템플릿·JSON·포트/ID 중복·lock 정합성 | 검증됨 (`make validate`) |
| ruff, shellcheck | 통과 (`make lint`) |
| 재현 가능 빌드 (같은 입력 → 같은 SPK 바이트) | 검증됨 (두 번 빌드 후 SHA-256 비교) |
| SPK 구조, INFO checksum, 바이너리 아키텍처(정적 ELF) | 검증됨 (추출 후 확인) |
| 자동화 테스트 | 없음 — 미검증(테스트 미실행) |
| **DSM 장비 설치·시작·중지·업그레이드·제거** | **미검증** |
| `postinst` 시점에 공유 폴더 링크(`/var/packages/<id>/shares/`)가 존재하는지 | 미검증 (DSM 7 resource worker 동작에 의존) |
| Git Server의 git 경로 `/var/packages/Git/target/bin` | 미검증 (없으면 시작 시 명확한 오류) |
| `.sc` 파일의 쉼표 구분 다중 포트 표기 | 미검증 (spksrc 관례를 따름) |
| 로고 라이선스(CC BY-SA 4.0) | 공식 출처 재확인 필요 (`src/icons/ATTRIBUTION.md`) |
