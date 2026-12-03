# PostgreSQL 패키지

PGDG(PostgreSQL 공식 Debian 저장소)의 bookworm 패키지와, 그 프로그램이 쓰는 Debian bookworm 공유 라이브러리를
다시 포장한 서버·클라이언트 패키지다. glibc와 시간대 데이터(`/usr/share/zoneinfo`)는 DSM의 것을 쓴다.

**아직 어느 아키텍처도 실제 NAS에 설치해 확인하지 않았다**([검증 상태](#검증-상태)). 아래 명령도 장비에서 실행해 보기 전이다.

| 채널 | 패키지 ID | 동봉 메이저 | 포트 | 기본 공유 폴더 |
| --- | --- | --- | --- | --- |
| pg18 | `scripton-postgresql-18` | 15~19 (기본 18) | 기본 5433 (루프백) | `scripton-postgresql` |

패키지 ID는 기존 18 설치와의 호환을 위해 유지한다. 설치 마법사에서 PostgreSQL 15~19를 선택할 수 있고, 기본값은 18의 최신 마이너다. 각 인스턴스는 선택한 버전의 서버·클라이언트와 라이브러리를 사용한다. SPK의 버전과 인스턴스의 실제 PostgreSQL 버전은 관리 화면에서 구분해 확인한다.

## 런타임 구성

- 실행 사용자: 패키지 전용 사용자 `scripton-postgresql-18` (root 아님)
- 접속: TCP `127.0.0.1`·`::1`의 인스턴스별 포트(기본 5433). **Unix 소켓은 만들지 않으므로 `-h 127.0.0.1`을 항상 지정한다.**
  DSM이 자체 PostgreSQL에 5432와 기본 소켓을 쓰기 때문이다.
- DSM 관리자용 바로가기에서 인스턴스를 관리한다. TCP 포트는 NAS 내부에서만 사용한다. LAN이나 인터넷에서 접속하는 구성은 지원하지 않는다.
- 인증: `scram-sha-256`
- 클러스터: UTF8이며, 새 클러스터의 로캘 초기화 옵션은 메이저별로 적용한다.
- 포함: `postgresql-18`과 `postgresql-client-18`의 프로그램(`psql`, `pg_dump`, `pg_basebackup` 등)과 contrib 확장
- 제외: JIT(LLVM, `jit = off`), Cyrus SASL 플러그인, 그 밖의 확장 패키지(PL/Python, pgvector 등)

## 명령 실행

번들 프로그램은 래퍼 `bin/pg`로 실행한다. 래퍼가 그 프로세스에만 번들 라이브러리 경로(`LD_LIBRARY_PATH`)를 설정한다.
PATH에 있는 `psql`은 DSM의 것이므로 전체 경로를 쓴다.

```sh
PG=/var/packages/scripton-postgresql-18/target/bin/pg
$PG psql -h 127.0.0.1 -p 5433 -U postgres
```

NAS에 SSH로 접속한 계정에서 실행하는 것을 전제로 한다(실행 권한은 장비에서 미확인).

## 공유 폴더 구조

```
<share>/
  data/                        클러스터(PGDATA), 모드 0700
    postgresql.conf            initdb 생성. 끝에 include_dir = 'conf.d'
    pg_hba.conf
    conf.d/00-scripton.conf    패키지 기본값 (최초 생성 후 덮어쓰지 않음)
    log/postgresql-<요일>.log   요일별 로그, 일주일 뒤 덮어씀
```

`/var/packages/scripton-postgresql-18/var/postgresql-console.log`에는 서버 시작 단계의 출력이 쌓인다(패키지 센터 "로그" 버튼).

설정을 바꾸려면 `data/conf.d/10-local.conf`처럼 뒤 순서의 파일을 추가하고 패키지를 재시작한다.
`ALTER SYSTEM`으로 쓴 값(`postgresql.auto.conf`)은 이 파일들보다 우선한다.

## 설치와 재설치

DSM 빌드 72806 이상에서는 **기본 공유 폴더 사용**, **기존 공유 폴더 선택**, **새 공유 폴더 만들기** 중 하나를 고른다. 기본 이름은 `scripton-postgresql`이다. 기존 폴더를 선택한 뒤에는 서버 데이터 재사용 여부를 별도로 지정한다. 다른 볼륨을 사용하려면 제어판에서 공유 폴더를 만든 뒤 선택한다. 이전 빌드에서는 기본 이름이 채워진 목록에서 기존 폴더를 선택하거나 새 이름을 입력한다. 새 클러스터의 기본 포트는 5433이며, 다른 NAS 서비스와 겹치면 빈 포트를 선택한다. 새 설치에는 `postgres` 비밀번호가 필요하다. 설치 후 **PostgreSQL Manager → primary → 계정 및 데이터베이스 관리 → 앱 로그인과 소유 DB 생성**에서 Forgejo 같은 앱의 계정과 DB를 만든다. 이전 설치의 데이터를 사용하려면 마법사에 원래 공유 폴더 이름(예: `scripton-postgresql-18`)을 입력한다.

같은 PostgreSQL 메이저의 기존 클러스터를 재사용하면 기존 포트와 계정, 설정이 유지된다. 다른 메이저이거나 불완전한 데이터 디렉터리는 설치 오류로 표시된다. 초기화가 실패하면 임시 디렉터리를 보존한다. 18.7-5부터 오류 창에 표시된 `initdb.log`에서 처음 발생한 오류를 확인한다. 제거 마법사에서 보존될 공유 폴더와 등록된 인스턴스를 확인한다. 활성 이관이 있으면 해당 인스턴스의 Manager에서 완료하거나 복구한 뒤 제거한다. 패키지를 제거해도 공유 폴더는 남는다.

18.7-3 실기기 설치에서 `invalid permissions`로 초기화가 중단되고, 이어진 DSM 업그레이드가 재사용할 데이터를 찾지 못한 사례가 있다. 18.7-5는 새 디렉터리를 먼저 만들고 패키지 계정 소유와 모드 0700을 확인한 뒤 초기화한다. 첫 설치가 실패해 DSM에 패키지만 등록됐다면 패키지 센터에서 패키지만 제거하고, 공유 폴더를 보존한 뒤 새 설치 마법사를 실행한다. 기존 운영 데이터 폴더의 권한을 일괄 변경할 필요는 없다.

## DSM 인스턴스 관리

DSM 관리자 계정으로 로그인하고 패키지의 Manager를 연다. `primary`는 기존과 같은 `<공유 폴더>/data`를 사용한다. 인스턴스를 추가하면 `<공유 폴더>/instances/<이름>/data`에 독립 클러스터가 생성된다. 추가 직후에는 중지 상태이므로 **시작**을 누른 뒤 표시된 포트로 접속한다. 각 클러스터의 역할, 관리자 비밀번호, 데이터베이스 및 연결 수는 독립적이다.

**실시간 상태**를 펼치면 데이터베이스와 역할, 세션 상태를 5초 간격으로 조회한다. 갱신을 일시 정지하거나 수동으로 갱신할 수 있다. 기존 클러스터에 모니터링 계정이 없으면 **계정 및 데이터베이스 관리 → 모니터링 계정 설정**에서 해당 클러스터의 `postgres` 비밀번호를 입력한다. DSM 관리자 로그인과 DB 로그인은 별개다. 앱 DB 생성과 로그인 변경 시에는 해당 인스턴스의 DB 관리자 비밀번호를 다시 입력한다.

## 애플리케이션 DB 만들기

슈퍼유저를 앱에 그대로 주지 말고 역할과 DB를 따로 만든다. `\password`는 비밀번호를 입력받아 해시해서 보내므로
셸 기록이나 프로세스 목록에 남지 않는다.

```sql
-- $PG psql -h 127.0.0.1 -p 5433 -U postgres
CREATE ROLE forgejo LOGIN;
\password forgejo
CREATE DATABASE forgejo OWNER forgejo ENCODING 'UTF8' TEMPLATE template0;
```

`psql -c "... PASSWORD '...'"`처럼 비밀번호를 명령에 적지 않는다.
자동 실행에는 `~/.pgpass`(모드 0600) 또는 `PGPASSFILE`을 쓴다.

### Forgejo 연결

Forgejo 첫 설치 마법사에서 `postgres`를 선택하고 위에서 만든 빈 DB와 사용자, 비밀번호를 입력한다.
기본 호스트는 `127.0.0.1`, 포트는 `5433`이다. Stable과 LTS에는 각각 다른 빈 DB와 사용자를 지정한다.
원격 서버를 입력하면 호스트 이름과 일치하는 신뢰된 TLS 인증서가 필요하다. PostgreSQL 통합 패키지는
연결 확인에 사용하므로 먼저 설치한다. DB 이름과 사용자 이름은 영문 또는 밑줄로 시작하고 영문, 숫자,
밑줄, 하이픈을 사용할 수 있다.

설치 중 DB 이전이나 관리자 생성에 실패하면 부분적으로 생성된 DB가 남을 수 있다. 기존 데이터는
자동으로 지우지 않으며, 실패한 DB를 확인해 복구하거나 새 빈 DB를 준비한 뒤 다시 설치한다.
마법사의 기본 선택으로 기존 `app.ini`가 있는 공유 폴더를 지정하면 기존 DB 설정을 유지한다.
새 설치는 빈 공유 폴더와 빈 전용 DB를 사용한다.

수동 설정 예시는 다음과 같다([설정 항목](https://forgejo.org/docs/latest/admin/config-cheat-sheet/#database-database)).

```ini
[database]
DB_TYPE  = postgres
HOST     = 127.0.0.1:5433
NAME     = forgejo
USER     = forgejo
PASSWD   = `비밀번호`
SSL_MODE = disable
```

마법사의 기본값은 SQLite다. 수동 설정 예시는 **미검증**이며 기존 SQLite 데이터를 옮기거나 새 DB에
관리자를 만드는 절차는 패키지가 제공하지 않는다.

## 백업과 복원

관리 화면에서 한 인스턴스를 백업하려면 해당 인스턴스를 중지한 뒤 **인스턴스 백업 → 백업하기**를 누른다. 완료되면 `<공유 폴더>/instance-backups/<이름>/` 아래의 파일 경로가 표시된다. 물리 백업에는 데이터 디렉터리와 설치된 런타임 선택값, 모니터링 자격 파일이 들어간다. 복원에는 같은 아키텍처와 호환되는 같은 메이저의 PostgreSQL이 필요하다. 외부 테이블스페이스나 링크를 사용하는 클러스터는 별도 논리 백업을 사용한다. 백업 중에도 상태를 볼 수 있으며 시작·중지 등 패키지 제어 작업은 완료 후 진행한다.

중지된 추가 인스턴스는 이름을 확인하고 관리 목록에서 제거할 수 있다. 제거 시 원본은 `<공유 폴더>/.retired-instances/` 아래로 이동하며 화면에 보존 경로가 표시된다. 기본 인스턴스 `primary`의 수명 주기는 패키지 센터에서 관리한다.

**서버가 실행 중인 상태에서 공유 폴더를 복사(Hyper Backup 포함)하면 일관된 사본이 아니다.** 둘 중 하나를 쓴다.

- 논리 백업(권장):

  ```sh
  # 역할을 포함한 전체. 비밀번호를 DB마다 묻지 않도록 .pgpass를 준비한다
  $PG pg_dumpall -h 127.0.0.1 -p 5433 -U postgres -f <백업 경로>/all.sql
  # DB 하나
  $PG pg_dump -h 127.0.0.1 -p 5433 -U postgres -Fc -f <백업 경로>/forgejo.dump forgejo
  ```

- 패키지를 **중지한 뒤** 공유 폴더를 백업한다. 이 사본은 같은 메이저·같은 아키텍처에서만 쓸 수 있다.

덤프에는 데이터와 비밀번호 해시가 들어 있으므로 접근을 제한한 위치에 둔다.
복원:

- `pg_dumpall` 파일: `$PG psql -h 127.0.0.1 -p 5433 -U postgres -X -f <백업 경로>/all.sql postgres`
- `-Fc` 파일: 필요한 역할(`pg_dump`는 역할을 담지 않는다)과 빈 DB를 만든 뒤
  `$PG pg_restore -h 127.0.0.1 -p 5433 -U postgres -d <DB> <파일>`

복원을 실제로 해 보기 전에는 백업을 믿지 않는다.

## 업그레이드

### 새 설치와 마이너 선택

설치 마법사와 **인스턴스 추가**에서 메이저를 선택한다. **최신 마이너 추적**은 선택한 메이저에서 패키지가 제공하는 최신 버전을 사용한다. **특정 마이너 고정**은 선택한 버전을 계속 사용하므로 이후 보안·오류 수정을 받으려면 직접 업데이트해야 한다. 실행 중인 서버의 정확한 버전과 업데이트 정책은 인스턴스 카드에서 확인한다.

기존 18 클러스터의 데이터 경로, 포트와 계정은 재사용한다. 서버마다 데이터 디렉터리가 다르므로 16과 19를 한 NAS에서 다른 포트로 실행할 수 있다. DB를 사용하는 앱의 점검 시간에 마이너를 적용한다. 적용 전 해당 릴리스 노트에서 재색인 등 후속 조치를 확인한다. [PostgreSQL 릴리스 노트](https://www.postgresql.org/docs/release/)

### 메이저 이관 (예: 16 → 19)

1. 인스턴스 카드의 **버전 업데이트 및 메이저 이관**을 열고 대상 버전과 방식을 선택한다. 논리 방식은 원본을 덤프하고 새 클러스터에 복원한다. 복사 방식은 대상 메이저의 `pg_upgrade --check`로 호환성을 확인하고 파일을 복사한다.
2. 여유 공간과 확장 호환성을 확인하고 앱 쓰기를 중지한다. 작업을 시작하면 서비스가 중단된다. 작업 백업과 원본 데이터는 인스턴스의 `manager/migration` 아래에 보관된다. 같은 볼륨에 있으므로 장애 복구용 별도 백업도 준비한다.
3. 마법사가 준비 완료를 표시하면 **검증한 대상으로 전환**하거나 **전환 전 원본 복구**를 선택한다. 전환 전까지 앱은 중지한 상태로 둔다. 진행 상태는 관리 화면을 다시 열어 확인할 수 있다.
4. 전환 후에는 같은 포트에서 앱 접속과 주요 데이터를 확인한다. 대상이 서비스 쓰기를 받을 수 있게 된 뒤에는 원본으로 자동 복귀하지 않는다. 19에서 발생한 쓰기를 보존해야 하기 때문이다.

메이저를 건너뛰는 이관은 중간 메이저의 릴리스 노트와 확장의 지원 범위도 확인한다. 복제 슬롯이나 사용자 테이블스페이스 등 자동 이전 대상에서 제외되는 구성이 있으면 원본을 유지하고 전용 이관 절차를 사용한다. [PostgreSQL 버전 정책](https://www.postgresql.org/support/versioning/) · [pg_upgrade](https://www.postgresql.org/docs/19/pgupgrade.html)

### 이관 중단 시 복구

시작 전 작업 폴더가 있는 볼륨에서 **원본 데이터 디렉터리의 파일 크기 합계 × 3 + 256 MiB** 이상의 여유 공간을 확보한다. 예를 들어 원본이 10 GiB이면 최소 30 GiB + 256 MiB가 필요하다. 이는 시작 전 검사 기준이며 덤프·복원이 사용하는 실제 공간은 데이터에 따라 달라진다.

관리 화면을 다시 열어 해당 인스턴스의 **버전 업데이트 및 메이저 이관**에서 상태와 단계를 함께 확인한다. 재부팅 후에도 같은 작업 기록에서 이어갈 수 있다.

| 화면 상태와 단계 | 할 일 | 데이터와 서비스 |
| --- | --- | --- |
| 처리 중 · 전환 중 · 원본 복구 중 | 진행 중인 작업의 결과를 기다린다. | 해당 인스턴스의 관리 작업은 직렬로 실행된다. |
| 전환 대기 | **검증한 대상으로 전환** 또는 **전환 전 원본 복구**를 선택한다. | 원본과 검증된 대상이 모두 정지해 있다. |
| 작업 중단·실패, 대상 시작 전 | 활성 작업에 **전환 전 원본 복구**가 표시되면 선택한다. | 원본 데이터와 런타임을 복원하고 이전 실행 상태로 돌아간다. |
| 전환 중 장애, 활성 작업 단계가 `target-starting` 또는 `completed` | **대상 확인 및 전환 완료**를 선택한다. | 대상이 이미 쓰기를 받았을 수 있다. 대상의 신원을 확인한 뒤 그 데이터를 유지하며 전환을 마친다. |

## 주의: 서버가 실행하는 외부 명령

서버와 `psql`이 띄우는 명령은 번들 `LD_LIBRARY_PATH`를 물려받는다. 대상은 `archive_command`, `restore_command`,
`COPY ... PROGRAM`, `psql`의 `\!`와 `\copy ... PROGRAM` 등이다. DSM 프로그램(`rsync`, `ssh`, `openssl` 등)이
번들 라이브러리를 로드해 실패하거나 다르게 동작할 수 있다. 명령 앞에서 변수를 지운다.

```ini
archive_command = 'unset LD_LIBRARY_PATH; /path/to/archive.sh "%p" "%f"'
```

그 스크립트에서 PostgreSQL 프로그램을 다시 부를 때는 `bin/pg` 래퍼를 쓴다. 이 방법은 장비에서 **미검증**이다.

## 지원 기간과 업데이트

| 대상 | 지원 종료 | 근거 |
| --- | --- | --- |
| 동봉 Debian 12 라이브러리 (LTS) | 2028-06-30 | [Debian wiki: LTS/Bookworm](https://wiki.debian.org/LTS/Bookworm) |
| PostgreSQL 15 | 2027-11-11 | [Versioning policy](https://www.postgresql.org/support/versioning/) |
| PostgreSQL 16 | 2028-11-09 | [Versioning policy](https://www.postgresql.org/support/versioning/) |
| PostgreSQL 17 | 2029-11-08 | [Versioning policy](https://www.postgresql.org/support/versioning/) |
| PostgreSQL 19 | 2031-11-19 | [Versioning policy](https://www.postgresql.org/support/versioning/) |
| PostgreSQL 18 | 2030-11-14 | [Versioning policy](https://www.postgresql.org/support/versioning/) |

라이브러리 지원이 먼저 끝나므로 **2028-06-30 전에** 이전 계획이 필요하다.

- 매일 도는 `upstream-update` 워크플로가 PostgreSQL 마이너 릴리스와 동봉 라이브러리 변경을 감지해 PR을 연다([release.md](release.md)).
- `libpq5`는 PGDG 방침에 따라 최신 메이저(현재 19)의 것을 쓴다. PGDG `main` 저장소는 `libpq5`를 최신 메이저에서만 배포하며,
  최신 libpq는 이전 버전 서버와 호환된다([PGDG Apt FAQ 3.4](https://wiki.postgresql.org/wiki/Apt/FAQ)).

## 라이선스와 상표

PostgreSQL은 PostgreSQL License(`packages/postgresql/LICENSE`)를 따른다. 동봉한 Debian 패키지는 각자의 라이선스를
따르며(GPL·LGPL 포함) 전문은 `target/usr/share/doc/<패키지>/copyright`에 있다. 대응 소스 링크는 릴리스 노트에 있다.

Postgres, PostgreSQL, Slonik 로고는 PostgreSQL Community Association of Canada의 상표다.
이 패키지는 PostgreSQL 프로젝트와 제휴하거나 보증받은 것이 아니며, 코끼리 로고를 쓰지 않는다.

## 검증 상태

| 항목 | 상태 |
| --- | --- |
| 저장소 `Release.gpg`를 고정 키로 검증, 색인과 `.deb`의 SHA-256 일치 | 확인 (`make lock`) |
| 매니페스트·템플릿·JSON·포트/ID 중복·lock 정합성 | 확인 (`make validate`) |
| ruff, shellcheck | 통과 (`make lint`) |
| 두 아키텍처의 ELF 검사(필요 라이브러리, glibc 2.36 이하, 머신 타입) | 통과 (`make build`) |
| 18.7-3 최종 SPK의 아홉 런타임 실행 파일, 관리 코드와 패키지 체크섬 | x86_64·aarch64 산출물 내용 확인 |
| 마이너 고정 인스턴스의 패키지 업데이트 후 동일 버전 재시작 | DSM 미검증 |
| 16 → 19 논리 덤프·복원 및 앱 재접속 | DSM 미검증 |
| 16 → 19 `pg_upgrade --check` 및 복사 이관 | DSM 미검증 |
| 전환 도중 재부팅 후 원본 복구 또는 대상 확인·완료 | DSM 미검증 |
| 동봉 패키지마다 `copyright` 파일 존재 | 확인 (SPK 내용 확인) |
| 변조된 색인·잘못된 고정 키를 거부하는지 | 미검증(테스트 미실행) |
| 패키지 스크립트 실행, 자동화 테스트 | 미검증(테스트 미실행) |
| x86_64 NAS의 glibc 2.36, 로더, `/usr/share/zoneinfo` | 확인 (사용자 보고, DSM 7.2.2-72806) |
| aarch64 NAS의 로더·glibc | 미검증 |
| DSM 설치·시작·중지·업그레이드·제거·재설치 (x86_64, aarch64) | **미검증** |

장비에서 확인할 항목:

1. 설치 후 `pg_ctl status`(패키지 센터 상태)와 `psql` 접속
2. `$PG pg_config --sharedir`이 패키지 설치 경로를 가리키는지
3. ACL 공유 폴더에서 0700 검사 통과, `/dev/shm` 존재
4. `initdb`의 `--pwfile=/dev/stdin`과 로캘 옵션, `locale -a` 관련 경고
5. `pg_ctl`·`initdb`가 띄우는 DSM `/bin/sh`가 번들 `LD_LIBRARY_PATH`를 물려받아도 동작하는지
6. 중지·시작·업그레이드 후, 그리고 같은 폴더로 재설치한 뒤 데이터 유지
7. 재설치한 패키지 사용자가 이전 `data/`의 소유자(UID)와 같은지(다르면 0700인 클러스터를 읽지 못한다)
8. aarch64: `ls -l /lib/ld-linux-aarch64.so.1`과 glibc 버전

설치를 확인한 아키텍처는 `package.toml`의 `unverified_arches`에서 뺀다.
