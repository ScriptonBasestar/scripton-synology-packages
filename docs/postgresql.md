# PostgreSQL 패키지

PGDG(PostgreSQL 공식 Debian 저장소)의 bookworm 패키지와, 그 프로그램이 쓰는 Debian bookworm 공유 라이브러리를
다시 포장한 서버·클라이언트 패키지다. glibc와 시간대 데이터(`/usr/share/zoneinfo`)는 DSM의 것을 쓴다.

**아직 어느 아키텍처도 실제 NAS에 설치해 확인하지 않았다**([검증 상태](#검증-상태)). 아래 명령도 장비에서 실행해 보기 전이다.

| 채널 | 패키지 ID | 버전 | 포트 | 기본 공유 폴더 |
| --- | --- | --- | --- | --- |
| pg18 | `scripton-postgresql-18` | 18.7 | 5433 (루프백) | `scripton-postgresql-18` |

PostgreSQL 메이저 버전마다 패키지가 따로다. 데이터 디렉터리 형식이 메이저마다 달라서, 한 패키지 안에서는 마이너 업데이트만 한다.

## 런타임 구성

- 실행 사용자: 패키지 전용 사용자 `scripton-postgresql-18` (root 아님)
- 접속: TCP `127.0.0.1`·`::1`의 5433만. **Unix 소켓은 만들지 않으므로 `-h 127.0.0.1`을 항상 지정한다.**
  DSM이 자체 PostgreSQL에 5432와 기본 소켓을 쓰기 때문이다.
- 방화벽 규칙과 DSM 바로가기는 만들지 않는다. LAN이나 인터넷에서 접속하는 구성은 지원하지 않는다.
- 인증: `scram-sha-256`
- 클러스터: UTF8, `builtin` 로캘 제공자 `C.UTF-8`. 문자열 정렬은 코드 포인트 순서다.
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

마법사에서 전용 공유 폴더와 슈퍼유저 `postgres`의 비밀번호(줄바꿈 없이 12자 이상, 두 번 입력)를 받는다.
`postinst`는 `<share>/data.new`에 클러스터를 만들고, 모두 성공했을 때만 `data`로 이름을 바꾼다.

| 폴더 상태 | 동작 |
| --- | --- |
| `data`가 없거나 비어 있음 | 새 설치에서만 클러스터 생성. 업그레이드라면 중단 |
| 기존 클러스터의 `PG_VERSION` 또는 `global/pg_control`이 없거나 제어 파일이 비어 있음 | 업그레이드 중단. 기존 공유 폴더와 접근 권한 확인 |
| `data`에 18 클러스터가 있음 | 그대로 사용. **마법사 비밀번호는 무시하고 기존 비밀번호가 유지된다** |
| `data`에 다른 메이저의 클러스터가 있음 | 설치 실패 |
| `data`에 클러스터가 아닌 파일이 있음 | 설치 실패 |
| `data`를 패키지 사용자가 읽을 수 없고 비어 있지 않음 | 설치 실패. 안의 내용은 바꾸지 않는다. 소유자·권한을 확인한다 |
| `data.new`가 남아 있음 (중단된 설치) | 설치 실패. 확인 후 직접 지운다 |

- 기존 클러스터를 재사용할 때도 마법사의 비밀번호 칸은 채워야 설치가 진행된다.
- 슈퍼유저 비밀번호를 잃어버렸을 때의 복구 절차는 이 패키지가 제공하거나 검증하지 않았다.
- 공유 폴더가 `chmod 700`을 유지하지 않으면(Windows ACL 등) 설치가 실패한다. 다른 공유 폴더를 쓴다.
- 패키지를 제거해도 공유 폴더는 남는다.

## 애플리케이션 DB 만들기

패키지 리비전 18.7-3부터 NAS의 대화형 터미널에서 아래 명령으로 **새** DB와 같은 이름의 전용 계정을 만든다.
기본 포트 5433을 쓰는 로컬 패키지용이다. 이름은 영문 소문자로 시작하고 소문자·숫자·밑줄만 사용한다(최대 63자).

```sh
/var/packages/scripton-postgresql-18/target/bin/pg create-app forgejo_lts
```

먼저 `postgres` 비밀번호를 입력하고 앱 비밀번호를 두 번 입력한다. 성공하면 Forgejo 마법사의 DB와 사용자에
모두 `forgejo_lts`를 입력하고 앱 비밀번호를 사용한다. 다른 인스턴스는 새 이름을 쓴다.
도구는 기존 역할이나 DB를 재사용하지 않는다. 새 DB의 PUBLIC 권한을 회수하고 마지막에 앱 로그인을 허용한다.
다른 DB에 이미 부여된 PUBLIC 권한은 변경하지 않는다.

`CREATE DATABASE`는 트랜잭션 밖에서 실행되므로 중단 시 로그인 불가 역할이나 접속이 막힌 DB가 남을 수 있다.
접속이 끊겼다면 완료 여부부터 확인한다. 관리자로 `psql`에서 `\du forgejo_lts`와 `\l+ forgejo_lts`로 역할과
DB 소유자·권한을 대조한다. 기존 객체를 삭제하거나 권한을 임의로 바꾸지 않는다. DSM 실기기 동작은 미검증이다.

### 수동 생성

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
원격 서버를 입력하면 호스트 이름과 일치하는 신뢰된 TLS 인증서가 필요하다. PostgreSQL 18 패키지는
연결 확인에 사용하므로 먼저 설치한다. DB 이름과 사용자 이름은 영문 또는 밑줄로 시작하고 영문, 숫자,
밑줄, 하이픈을 사용할 수 있다.

새 설치에서는 마이그레이션 전에 접속한 DB와 역할을 조회한다. 기본 관리 DB인 `postgres`와 템플릿 DB,
슈퍼유저, UTF8 이외의 인코딩, 읽기 전용 연결은 거부한다. 현재 스키마는 `public`이어야 하며
앱 역할에 해당 스키마의 `USAGE`와 `CREATE` 권한이 필요하다. 일반 스키마에 테이블이나 시퀀스 등
기존 관계가 있으면 중단한다. 이 검사는 DB에 객체를 만들지 않으며 실제 마이그레이션 성공을 보장하지 않는다.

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

### 전용 앱 DB 백업 도구

18.7-4부터 패키지의 `bin/pg-app-backup`은 `pg create-app`으로 만든 로컬 DB 한 개를 다룬다.
기본 포트 5433에서 DB와 같은 이름의 앱 계정으로 접속한다. 백업 경로와 비밀번호 파일은
신뢰할 수 있는 상위 디렉터리에 두고, 다른 사용자에게 DSM ACL 접근 권한을 부여하지 않는다.

| 명령 형식 | 동작 |
| --- | --- |
| `save NAME DIRECTORY` | 현재 사용자의 0700 전용 절대 경로 아래 새 폴더에 custom 형식으로 덤프한다. 환경 변수 `PGPASSFILE`에 현재 사용자 소유의 0600 비밀번호 파일 절대 경로를 지정한다. 전체 덤프를 SQL로 디코딩한 뒤에만 SHA256 파일을 확정하고 표준 출력으로 폴더 경로를 반환한다. |
| `check BACKUP_DIRECTORY [MAX_HOURS]` | 반환된 폴더의 체크섬과 전체 디코딩을 검사한다. 양의 정수 시간 한도를 지정하면 SHA256 파일의 수정 시각도 확인한다. 복사할 때 시각을 유지한다. |
| `restore-new NAME BACKUP_DIRECTORY` | 신뢰하는 백업만 사용한다. 먼저 검사하고 대화형으로 새 DB와 전용 계정을 만든다. 새 앱 계정으로 원래 소유자·권한을 제외하고 한 트랜잭션에서 복원한다. 원본과 다른 미사용 이름이 필요하다. |

DSM 작업 스케줄러에서는 백업 작업의 종료 코드와 마지막으로 성공한 폴더 경로를 기록한다.
별도 점검에서 그 폴더에 대해 `check`와 경과 시간 한도를 사용하고 0이 아닌 종료 코드를 알림으로 연결한다.
덤프나 디코딩이 중단된 폴더에는 완료 기록이 없다. 도구가 일정을 등록하거나 사본을 삭제하지 않는다.

백업은 **암호화되지 않는다**. 체크섬은 손상 확인용이며 출처 인증 기능이 없다.
외부 보관 시 별도 암호화와 접근 통제를 적용한다. 복원이 실패해도 새 역할과 DB는 남을 수 있다.
DB 간 객체, 다른 역할, 확장 권한이 필요한 경우에는 별도 복구 계획이 필요하다.
실제 DSM에서의 동작과 앱 복원은 미검증이다. Forgejo를 정지한 상태에서 DB와 같은 시점의
공유 폴더를 별도로 보관하고, 격리 환경에서 로그인·저장소·LFS를 확인한다.

### 클러스터와 개별 DB의 수동 백업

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

### 마이너 (예: 18.7 → 18.8)

패키지 업데이트로 끝난다. 실행 중이면 `preupgrade`가 서버를 멈춘 뒤 프로그램을 바꾼다.
[PostgreSQL 릴리스 노트](https://www.postgresql.org/docs/18/release.html)에 후속 조치(`REINDEX` 등)가 있으면 직접 실행한다.
`<버전>-<revision>`의 revision만 오른 업데이트는 동봉 라이브러리나 패키징이 바뀐 것이다.

### 메이저 (다음 메이저 패키지가 나온 뒤)

새 메이저는 다른 패키지 ID·포트·공유 폴더를 쓴다. 이 패키지는 다른 메이저의 클러스터를 열지 않는다.

1. 백업한다.
2. 새 패키지를 **새 공유 폴더**로 설치한다.
3. 새 패키지의 `pg_dumpall`로 5433의 이전 서버를 덤프해 새 서버에 복원한다.
   `postgres` 역할이 이미 있다는 오류는 예상되는 것이고, 복원 뒤 `postgres` 비밀번호는 이전 서버의 값이 된다.
4. 확장, 콜레이션, 인증 설정, 릴리스 노트의 호환성 변경을 확인한 뒤 앱의 접속 포트를 바꾼다.

두 패키지 사이의 `pg_upgrade`는 지원하지 않으며 검증하지 않았다.

## 주의: 서버가 실행하는 외부 명령

서버와 `psql`이 띄우는 명령은 번들 `LD_LIBRARY_PATH`를 물려받는다. 대상은 `archive_command`, `restore_command`,
`COPY ... PROGRAM`, `psql`의 `\!`와 `\copy ... PROGRAM` 등이다. DSM 프로그램(`rsync`, `ssh`, `openssl` 등)이
번들 라이브러리를 로드해 실패하거나 다르게 동작할 수 있다. 명령 앞에서 변수를 지운다.

```ini
archive_command = 'unset LD_LIBRARY_PATH; /path/to/archive.sh "%p" "%f"'
```

그 스크립트에서 PostgreSQL 프로그램을 다시 부를 때는 `bin/pg` 래퍼를 쓴다. 이 방법은 장비에서 **미검증**이다.

## 지원 기간과 업데이트

| 대상 | 지원 종료 | 근거 (2026-11-30 확인) |
| --- | --- | --- |
| 동봉 Debian 12 라이브러리 (LTS) | 2028-06-30 | [Debian wiki: LTS/Bookworm](https://wiki.debian.org/LTS/Bookworm) |
| PostgreSQL 18 (마지막 릴리스) | 2030-11-14 | [Versioning policy](https://www.postgresql.org/support/versioning/) |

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
