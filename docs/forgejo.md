# Forgejo 패키지

## 채널

| 채널 | 패키지 ID | 버전 | HTTP | SSH | 기본 공유 폴더 |
| --- | --- | --- | --- | --- | --- |
| stable | `scripton-forgejo` | 17.0.2 | 8630 | 8631 | `scripton-forgejo` |
| LTS | `scripton-forgejo-lts` | 15.0.12 | 8635 | 8636 | `scripton-forgejo-lts` |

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

Forgejo 웹 설치 화면은 **열지 않는다**. `INSTALL_LOCK = false`인 채로 포트가 열려 있으면 먼저 접속한 사람이
관리자를 차지할 수 있기 때문이다. 대신 최초 설치 때 `postinst`가 다음을 한 번에 처리한다.

1. `forgejo generate secret`으로 `SECRET_KEY`, `JWT_SECRET`, `LFS_JWT_SECRET` 생성
2. `INSTALL_LOCK = true`인 `app.ini`를 임시 파일(`app.ini.new`)로 렌더링
3. `forgejo migrate`로 DB 생성, `forgejo admin user create --admin`으로 마법사에서 받은 관리자 계정 생성
4. 모두 성공했을 때만 `app.ini`로 확정. 중간에 실패하면 임시 파일을 지우므로 다시 설치하면 처음부터 진행된다

`INTERNAL_TOKEN`은 Forgejo가 첫 실행 때 만들어 `app.ini`에 기록한다. `postinst`는 LAN 주소를 `ip route get 1`로
추정해 `DOMAIN`/`ROOT_URL`에 넣는다. 도메인이나 역방향 프록시를 쓰면 `app.ini`에서 고치고 패키지를 재시작한다.

관리자 비밀번호는 Forgejo CLI에 stdin 입력 옵션이 없어 명령 인자로 넘긴다. 그 명령이 실행되는 짧은 동안 NAS의 로컬 프로세스 목록에서 보일 수 있다.

## 보안 경계

공유 폴더에 쓸 수 있는 사람은 `app.ini`나 저장소의 git hook을 바꿔 패키지 사용자 권한으로 코드를 실행할 수 있다.
그래서 **전용 공유 폴더**를 쓰고, 접근 권한은 패키지 사용자와 관리자에게만 준다. `postinst`는 `custom/conf`와 `data`를 `chmod 700`으로 만든다.
다만 DSM 공유 폴더 ACL은 POSIX 모드보다 우선할 수 있으므로 제어판에서 권한을 직접 확인해야 한다.
방화벽 정의(`.sc`)는 `port_forward="no"`라서 라우터 포트 포워딩 마법사에 제안되지 않는다.

## 백업

공유 폴더 하나만 백업하면 된다(Hyper Backup 등). 일관된 사본이 필요하면 패키지를 중지한 뒤 백업하거나
`forgejo dump`를 사용한다.

## 업스트림 버전 올리기

같은 메이저 안의 핫픽스는 `upstream-update` 워크플로가 매일 감지해 PR을 연다. 머지하면 릴리스가 발행된다([release.md](release.md)).
stable 채널에 새 메이저가 나오면 이슈만 열린다. 수동으로 올릴 때는 다음 순서를 따른다.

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
| 마법사 값이 `wizard_*` 환경 변수로 `postinst`에 전달되는지, `password` 항목 표시 | 미검증 (DSM 7 마법사 관례를 따름; 비어 있으면 설치가 명확한 오류로 실패) |
| `postinst`의 `migrate`·`admin user create` 실제 실행 | 미검증 (명령·옵션은 Forgejo CLI 문서로 확인) |
| GPG 판정: 종료 코드 0, `GOODSIG` 존재, 만료·폐기·오류 상태 거부, `VALIDSIG` 주 키 지문 일치 | 코드 반영, 실제 서명으로 `make lock --refresh` 재검증 |
| 로고 라이선스(CC BY-SA 4.0) | 공식 출처 재확인 필요 (`src/icons/ATTRIBUTION.md`) |
