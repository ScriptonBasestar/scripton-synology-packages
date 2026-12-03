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
- DB: 기본 SQLite (`<share>/data/forgejo.db`), 최초 설치 마법사에서 PostgreSQL 선택 가능
- 새 설치에서 HTTP·SSH 포트를 각각 지정할 수 있다. 기존 설치를 재사용하면 기존 포트를 유지한다. DSM 방화벽의 패키지 항목은 채널 기본 포트용이므로 포트를 변경하고 방화벽을 사용한다면 실제 포트에 맞는 허용 규칙을 추가한다.
- 백업 경로는 데이터를 보관하는 공유 폴더와 다른 공유 폴더에 지정한다. 직접 입력하는 형식은 `/volume번호/공유폴더명/하위폴더`다. 예를 들어 볼륨 2의 `nas-backups` 공유 폴더 안에 만든 `forgejo` 폴더는 `/volume2/nas-backups/forgejo`다. File Station에서 대상 폴더의 **속성 → 위치**로 실제 경로를 확인한다. 패키지 계정에 쓰기 권한이 필요하며, 지정한 경로는 업데이트·제거 마법사의 기본값이 된다.

## 용도별 인스턴스와 외부 주소

DSM 관리자 계정으로 로그인한 뒤 메인 메뉴에서 **Forgejo Instance Manager**를 연다.
목록에서 관리할 인스턴스를 찾고 그 이름 아래의 **도메인 연결**, **외부 주소와 프록시**, **관리자 계정**을 펼친다. 변경 미리보기와 적용은 같은 인스턴스 안에서 진행한다.
각 인스턴스에서 Forgejo 관리자 이름과 이메일을 확인하고 비밀번호를 재설정할 수 있다. 해당 관리자는 다음 로그인에서 새 비밀번호를 지정한다.
LTS는 **Forgejo LTS Instance Manager**를 사용한다. 기존 설치는 `primary`로 표시되며
설정이나 저장소를 이동할 필요가 없다. 처음 설치하면 내부 네트워크 주소로 접속하며, 외부 도메인은 설치 후 관리 화면에서 인스턴스별로 연결한다.

| 접속 방식 | 선택할 때 | 설치 후 접속 |
|---|---|---|
| 내부 네트워크(LAN) | 집이나 사무실에서 NAS 주소로 사용할 때. 도메인 입력은 생략한다. | `http://NAS의-LAN-IP:HTTP포트/` |
| DDNS 도메인 연결 | 소유한 도메인을 같은 NAS의 DSM 리버스 프록시로 연결할 때. 서비스 호스트명과 NAS의 DDNS 호스트명을 입력한다. | 관리 화면에서 CNAME·인증서·프록시 경로 확인 후 `https://서비스-호스트명/` |

외부 도메인을 사용하려면 DSM 제어판에서 역방향 프록시와 인증서를 준비하고 관리 화면에서 연결을 확인한 뒤 공개 주소를 적용한다. 설정을 완료할 때까지 기존 주소를 이용할 수 있다.

LAN을 선택하면 DNS와 인증서 설정 없이 설치된다. 실제 접근 가능 범위는 NAS 방화벽과
공유기의 기존 포트 전달 규칙에 따른다.

1. 인스턴스 추가에서 `work`처럼 용도를 나타내는 이름, NAS에서 사용하지 않는 HTTP·SSH 포트,
   접속 방식과 관리자 계정을 입력한다. 예를 들어 업무용은 HTTP 8640, SSH 8641을 사용할 수 있다.
2. SQLite를 선택하면 해당 인스턴스에 DB 파일을 만든다. PostgreSQL을 선택하면 해당
   인스턴스 전용 DB와 계정을 먼저 준비한다. [PostgreSQL 준비 절차](postgresql.md)
3. 인스턴스를 시작한다. 추가 인스턴스의 설정·저장소·LFS·SQLite DB는
   `<share>/instances/<이름>/` 아래에 저장한다. 관리자와 사용자는 각 Forgejo에서 따로 관리한다.
   한 패키지의 인스턴스들은 Forgejo 버전과 DSM 실행 계정을 공유하며 함께 업그레이드된다.
4. 리버스 프록시가 같은 NAS에 있으면 HTTP 수신 주소로 `127.0.0.1`을 사용한다.
   예를 들어 DSM 리버스 프록시의 원본은 `https://git.example.net:443`,
   대상은 `http://127.0.0.1:8640`으로 설정한다. 프록시가 다른 장비에 있다면
   대상에 NAS의 LAN 주소를 사용하고, NAS 방화벽에서 프록시가 해당 포트에 접근하도록 설정한다.
   외부 DNS와 인증서는 프록시에서 관리한다. Git over SSH에는 인스턴스별 SSH 포트를 사용한다.

기존 인스턴스의 외부 URL 또는 수신 주소를 변경할 때는 관리 화면에서 변경값을 미리 확인한다.
추가 인스턴스 포트는 설치 시 등록하는 DSM 방화벽 서비스 정의에 포함되지 않는다.
백업할 때는 인스턴스별 데이터와 PostgreSQL DB를 함께 확인한다.

### DDNS 하나에 서비스 도메인 두 개 연결하기

1. DSM에서 NAS의 DDNS 호스트명을 준비한다. 도메인의 DNS 관리 화면에서
   `git.example.net`과 `work-git.example.net`에 각각 CNAME을 만들고 두 레코드의 대상을
   같은 DDNS 이름(예: `my-nas.synology.me`)으로 지정한다.
2. DSM의 **제어판 → 로그인 포털 → 고급 → 역방향 프록시**에서 원본 HTTPS 호스트마다 규칙을 만든다.
   두 규칙 모두 443 포트를 쓰고, 대상은 각각 기본 인스턴스 HTTP `127.0.0.1:8630`과
   업무용 인스턴스 HTTP `127.0.0.1:8640`으로 지정한다. 실제 화면에서 해당 인스턴스의 포트를 확인한다.
3. DSM에서 각 서비스 호스트명이 포함된 인증서를 발급하거나 가져와 해당 서비스에 지정한다.
   외부에서 NAS의 443 포트에 도달할 수 있어야 한다. DSM 내장 Let's Encrypt로 사용자 지정
   도메인의 인증서를 발급·갱신할 때는 80 포트 도달 조건도 확인한다.
   [Synology 인증서 발급 안내](https://kb.synology.com/en-us/DSM/tutorial/How_to_enable_HTTPS_and_create_a_certificate_signing_request_on_your_Synology_NAS)
4. 인스턴스를 시작하고 관리자 화면에서 도메인 연결을 진행한다. DNS 확인은
   Cloudflare의 공개 DNS에 서비스 호스트명의 CNAME을 조회한다. DNS 프록시나 CNAME 평탄화를
   사용하는 구성에서는 공개 조회로 CNAME이 보이지 않을 수 있다. 확인 링크를 만든 뒤 휴대폰의
   Wi-Fi를 끄고 해당 인스턴스의 HTTPS 확인 링크를 연다. 인증서 경고 없이 표시된 확인값을
   관리자 화면에 입력한다. 다른 인스턴스의 응답으로는 확인을 마칠 수 없다.
5. 변경할 공개 URL을 검토하고 적용한다. 두 도메인에 각각 로그인해 예상한 저장소가 보이는지,
   HTTPS 복제 주소의 호스트명이 각각 올바른지 확인한다.

이 절차는 HTTP/HTTPS 웹 접속과 Git over HTTPS에 적용된다. Git over SSH는 별도로
인스턴스의 SSH 포트와 방화벽 경로를 사용한다.

인증서 경고가 보이면 DSM에서 서비스용 인증서를 지정한 뒤 다시 접속한다. HTTPS 접속이
되는데 확인 링크가 404이면 해당 호스트의 프록시 대상 포트와 Forgejo 실행 상태를 확인한다.
외부에서 연결 자체가 되지 않으면 공유기 포트 전달, NAS 방화벽, 통신사의 공인 IP 제공 여부를
확인한다. 이 마법사는 NAS로 들어오는 연결을 사용하며 중계 서버를 제공하지 않는다.

## 공유 폴더 구조

```
<share>/
  custom/conf/app.ini    최초 설치 때 생성, 이후 관리자 소유 (재설치·업그레이드 시 덮어쓰지 않음)
  custom/conf/db-password.*  PostgreSQL 비밀번호 (PostgreSQL 사용 시)
  data/forgejo.db        SQLite DB (SQLite 사용 시)
  data/lfs/              LFS 객체
  repositories/          Git 저장소
  log/                   Forgejo 로그
```

`/var/packages/<id>/var/forgejo-console.log`에는 표준 출력·오류가 쌓인다(패키지 센터 "로그" 버튼).

## 최초 설정

Forgejo 웹 설치 화면은 **열지 않는다**. `INSTALL_LOCK = false`인 채로 포트가 열려 있으면 먼저 접속한 사람이
관리자를 차지할 수 있기 때문이다. 대신 최초 설치 때 `postinst`가 다음을 한 번에 처리한다.

설치 마법사의 기본 선택은 기존 `app.ini`가 있는 공유 폴더의 DB와 관리자 계정을 재사용한다.
공유 폴더가 비어 있으면 새로 설치한다. 「빈 공유 폴더에 새로 설치」를 선택하면 폴더가
비어 있어야 한다. DSM이 만든 `#recycle`과 `@eaDir`는 빈 폴더 검사에서 제외한다.
재사용할 때 관리자 및 DB 입력란은 비워 둘 수 있다.

새 설치에서는 SQLite 또는 PostgreSQL을 선택한다. PostgreSQL은 먼저 패키지를 설치하고 빈 전용 DB와
사용자를 준비한 뒤 호스트, 포트, DB 이름, 사용자 이름과 비밀번호를 입력한다.
Stable과 LTS는 각각 별도의 DB를 사용한다. 준비 절차와 연결 조건은 [PostgreSQL 문서](postgresql.md)를 참고한다.
설치 중 일부 파일이 생성된 뒤 실패하면 해당 폴더를 보존하고 다른 빈 폴더를 선택한다.

1. `forgejo generate secret`으로 `SECRET_KEY`, `JWT_SECRET`, `LFS_JWT_SECRET` 생성
2. `INSTALL_LOCK = true`인 `app.ini`를 임시 파일(`app.ini.new`)로 렌더링
3. 관리자 이름을 Forgejo 규칙으로 먼저 검사(아래), 통과하면 `forgejo migrate`로 DB 생성, `forgejo admin user create --admin`으로 마법사에서 받은 관리자 계정 생성
4. 모두 성공했을 때만 `app.ini`로 확정. 중간에 실패하면 임시 설정 파일은 지우지만 DB에 부분 변경이 남을 수 있다.
   PostgreSQL DB는 내용을 확인해 복구하거나 새 빈 DB를 준비한 뒤 재설치한다.
   기존 데이터가 남은 공유 폴더는 자동으로 비우지 않는다

`INTERNAL_TOKEN`은 Forgejo가 첫 실행 때 만들어 `app.ini`에 기록한다. `postinst`는 LAN 주소를 `ip route get 1`로
추정해 `DOMAIN`/`ROOT_URL`에 넣는다. 도메인이나 역방향 프록시를 쓰면 `app.ini`에서 고치고 패키지를 재시작한다.

관리자 사용자 이름 규칙(Forgejo 15.x·17.x 소스 `validation.IsValidUsername`, `user.IsUsableUsername` 기준):

- 영문·숫자·`.`·`_`·`-`, 40자 이내, 영문이나 숫자로 시작하고 끝남, `.`·`_`·`-` 연속 금지
- 예약 이름은 대소문자를 구분하지 않는다. `api`, `metrics`, `v2`, `assets`, `attachments`, `avatar`,
  `avatars`, `repo-avatars`, `captcha`, `login`, `org`, `repo`, `user`, `admin`, `explore`, `issues`,
  `pulls`, `milestones`, `notifications`, `report_abuse`, `favicon.ico`, `manifest.json`, `robots.txt`,
  `sitemap.xml`, `ssh_info`, `swagger.v1.json`, `ghost`, `gitea-actions`, `forgejo-actions`, `actor`
- `admin`은 Forgejo의 사이트 관리 경로 `/admin`에 예약되어 있다. `siteadmin`처럼 다른 이름으로 만든 계정에
  관리자 권한을 부여한다. `.keys`, `.gpg`, `.rss`, `.atom`, `.png`로 끝나는 이름도 사용할 수 없다
- 마법사가 입력 단계에서 막고, `postinst`가 DB를 건드리기 전에 한 번 더 검사한다.
  마법사는 예약 이름과 접미사의 대소문자 변형도 입력 단계에서 막는다.
- Forgejo 업스트림이 예약어를 추가하면 `postinst`, 두 마법사 파일과 인스턴스 관리자 화면을 함께 고친다

관리자 비밀번호는 Forgejo CLI에 stdin 입력 옵션이 없어 명령 인자로 넘긴다. 그 명령이 실행되는 짧은 동안 NAS의 로컬 프로세스 목록에서 보일 수 있다.

## 보안 경계

공유 폴더에 쓸 수 있는 사람은 `app.ini`나 저장소의 git hook을 바꿔 패키지 사용자 권한으로 코드를 실행할 수 있다.
그래서 **전용 공유 폴더**를 쓰고, 접근 권한은 패키지 사용자와 관리자에게만 준다. `postinst`는 `custom/conf`와 `data`를 `chmod 700`으로 만든다.
다만 DSM 공유 폴더 ACL은 POSIX 모드보다 우선할 수 있으므로 제어판에서 권한을 직접 확인해야 한다.
방화벽 정의(`.sc`)는 `port_forward="no"`라서 라우터 포트 포워딩 마법사에 제안되지 않는다.

## 트러블슈팅

비교한 패키지 버전과 판단 근거는 [Forgejo 개발 기록](devlog-forgejo.md)에 정리했다.

### 2026-12-02 · LTS 수동 설치가 루트 권한 경고에서 중단됨

**증상.** DSM 패키지 센터의 수동 설치에서 Forgejo LTS x86_64 `15.0.12-8`을 선택하면
“루트 권한으로 실행 중이므로 Forgejo LTS을(를) 설치할 수 없습니다”라는 메시지와 **확인** 버튼만
나타났다. 데이터 폴더 마법사에 들어가기 전이었다. 반면 “타사 개발자에서 제공되며 Synology에서
확인되지 않습니다”라는 안내에는 **취소 / 동의** 버튼이 있고, 동의하면 다음 단계로 진행할 수 있다.

**원인 확인.** 같은 NAS에서 다음 세 파일을 비교했다.

| LTS x86_64 설치 파일 | `conf/privilege` 차이 | 실기기 결과 |
|---|---|---|
| 공개 `15.0.12-3` | 패키지 전체에 `defaults.run-as = package` 적용 | 타사 패키지 안내에 동의한 뒤 데이터 폴더 마법사 진입 |
| 공개 `15.0.12-8` | 같은 기본값에 `app/manager.cgi`용 `executable` 항목 추가. 이 항목의 `run-as`도 `package` | 루트 권한 경고로 설치 차단 |
| 비교용 `15.0.12-8` | 공개 `-8`에서 해당 항목만 제거. 나머지 내부 파일 내용은 동일 | 새 설치 방식 선택란이 있는 데이터 폴더 마법사 진입 |

이 장비에서 차단을 유발한 차이는 커밋 `80d39fa`가 추가한 CGI 개별 권한 선언이었다.
공개 `-3`과 `-8` 모두 페이로드에 setuid·setgid 파일은 없었다. DSM이 내부적으로 이 항목을
루트 권한 경고로 분류한 세부 이유는 확인되지 않았다.

**조치와 확인 범위.** 수정 커밋 `7ec1b5a`에서 CGI 개별 선언을 제거하고 패키지 실행 계정과
관리 화면의 DSM 관리자 인증을 유지했다. DSM 보안 설정을 바꾸지 않고 비교했다.
수정판 `15.0.12-9` LTS x86_64 SPK는 마법사를 통과한 비교용 SPK와 대조해 버전·변경 설명을
담은 `INFO`만 내용이 달랐다. 기록 시점에 확인한 실기기 결과는 비교용의 **마법사 진입**까지다.
수정판의 확인 순서는 **설치 완료 → 패키지 시작 → DSM 관리자 계정으로 Forgejo LTS Instance Manager 열기**다.

### 인스턴스 추가 시 요청 출처 오류

`-18`에서 “변경 요청을 보내기 전 인증 확인에 실패했습니다. 요청 출처가 DSM 주소와 일치하지 않습니다”가 뜨면 해당 제출은 사전 확인에서 끝난다. 인스턴스 생성 요청은 전송되지 않는다. 이 버전은 브라우저의 공개 주소를 CGI가 보는 프로토콜·호스트·포트와 비교했다. DSM 앞에서 HTTPS를 종료하는 구성에서는 두 주소가 다를 수 있다.

`-19`로 업데이트한 뒤 기존 관리 화면을 닫고 DSM 메뉴에서 다시 연다. 새 화면에서 발급한 세션 토큰으로 요청 출처를 확인한다. NAS의 DSM 보안 설정이나 Forgejo의 `ROOT_URL`을 변경할 필요는 없다.

### 2026-12-03 · LAN에서는 로그인 화면이 뜨고 DDNS 주소에서는 연결이 거부됨

LTS `15.0.12-9`에서 패키지는 실행 중이었고 LAN IP의 HTTP 8635 포트에서 로그인 화면이 열렸다. 패키지 센터는 DDNS 호스트의 같은 포트를 안내했지만, 실제 `custom/conf/app.ini`의 `DOMAIN`과 `ROOT_URL`에는 LAN IP가 들어 있었다.

먼저 LAN에서 서비스가 응답하는지 확인한다. 다음으로 활성 설정의 `[server]`에서 `ROOT_URL`과 `HTTP_PORT`를 확인한다. 공개 HTTPS 주소를 쓰는 구성이라면 DNS가 가리키는 주소, DSM 역방향 프록시의 소스 호스트·포트, 대상 HTTP 포트를 차례로 대조한다. 당시 자료로는 외부 연결이 거부된 지점을 특정할 수 없다.

### 2026-12-03 · Instance Manager를 열면 DSM 오류 페이지가 표시됨

브라우저 개발자 도구의 네트워크 탭에서 요청 경로, 메서드, HTTP 상태와 응답 본문을 함께 확인한다. 같은 형태의 DSM 오류 화면에서 실제로는 500과 403이 각각 관찰됐다. 이후 진단 GET은 200이었지만 본문은 “DSM 인증을 확인하지 못했습니다”였다. 셸에서 브라우저 세션 없이 실행한 `authenticate.cgi`의 종료값 5도 브라우저 로그인 실패를 입증하지 않는다.

DSM에 로그인한 탭의 메뉴에서 Instance Manager를 열어 **목록 조회**와 **변경 요청** 중 어느 쪽이 실패했는지 확인한다. 목록이 열리고 추가 버튼에서만 오류가 난다면 위의 ‘인스턴스 추가 시 요청 출처 오류’ 항목을 따른다. 진단을 공유할 때 쿠키와 토큰 값은 제외한다.

### 2026-12-03 · 백업 폴더를 눌러도 선택 목록이 열리지 않음

`-18` 설치 마법사는 NAS의 공유 폴더 열거에 실패하면 빈 목록을 표시했다. 하위 폴더를 열어 보는 기능도 없었다. 해당 NAS에서 목록을 비게 한 정확한 명령 결과는 수집되지 않았다.

`-19` 설치·업데이트 마법사는 DSM 빌드 72806 이상에서 **공유 폴더 보기 → 공유 폴더와 하위 폴더 열기 → 현재 폴더 선택**을 제공한다. 이전 DSM 7.2에서는 공유 폴더 선택과 절대 경로 입력을 제공한다. 직접 입력할 때는 File Station에서 대상 폴더의 **속성 → 위치**를 확인한다. 볼륨 2의 `nas-backups` 안에 만든 `forgejo` 폴더라면 `/volume2/nas-backups/forgejo`다. 폴더는 미리 만들고 패키지 계정에 쓰기 권한을 준다. 기록 시점에는 실기기에서 선택한 경로가 패키지 설정에 저장되는 단계까지 확인되지 않았다.

## 백업

SQLite를 사용하면 공유 폴더를 백업한다(Hyper Backup 등). PostgreSQL을 사용하면 공유 폴더와
PostgreSQL DB를 모두 백업한다. 일관된 사본을 위해 Forgejo를 중지하고 DB 백업 절차를 따른다.
PostgreSQL의 백업 방법은 [PostgreSQL 문서](postgresql.md#백업과-복원)를 참고한다.

### 패키지 센터에서 업데이트하기

동일한 채널의 새 SPK를 수동 설치하거나 패키지 센터에서 업데이트한다.
패키징 리비전만 바뀌면 전체 백업 경로는 선택 사항이다. Forgejo 자체 버전이 바뀌면
다른 공유 폴더에 백업 디렉터리를 미리 만들고 절대 경로를 입력한다.
예를 들어 `/volume1/nas-backups/forgejo`에 패키지 계정의 쓰기 권한을 부여한다.
DSM이 기존 서비스를 중지하면 먼저 백업 조건을 확인한다. 새 패키지는 설정 변경 및 서비스 시작 전에
파일과 PostgreSQL 덤프를 보관한다. 이 단계가 실패하면 원본 데이터를 유지하지만 DSM에서 패키지 복구가 필요할 수 있다.

업데이트는 모든 인스턴스의 접속 설정을 보존한다. DDNS로 전환하려면 업데이트 후
DSM 메뉴의 Instance Manager에서 인스턴스별 도메인 연결을 진행한다.
DSM이 표시하는 기본 HTTP 포트 바로가기는 루프백으로 수신하는 DDNS 인스턴스에 직접 접속할 수 없다.

### 데이터 보관 또는 백업 후 제거하기

패키지 센터의 제거 마법사는 공유 폴더, 등록 인스턴스, 보관되는 PostgreSQL DB를 표시한다.
기본 선택은 데이터 보관이다. **백업 후 삭제**를 선택하면 별도 공유 폴더 안의 기존 백업
디렉터리를 지정한다. 두 삭제 옵션 모두 표시된 공유 폴더명을 직접 입력해야 한다.
백업은 선택한 디렉터리에 `forgejo-<공유폴더>-*.tar`로 저장된다. 파일별 내용을
다시 읽어 검증한 뒤에만 삭제를 시작한다. **백업 없이 삭제**는 복구 사본을 만들지 않는다.
다른 용도의 파일이 최상위에 있거나 등록되지 않은 인스턴스 또는 외부 저장 경로를 발견하면 작업을 중단한다.

백업 파일의 `data/`는 공유 폴더 내용이고 `postgres/`는 인스턴스별 PostgreSQL 덤프다.
복구 시에는 Forgejo를 중지하고 동일한 공유 폴더 구조와 패키지 계정의 권한을 복원한 뒤
PostgreSQL을 쓰는 인스턴스의 DB를 같은 시점의 덤프로 복원한다. 마지막으로 같은 채널 패키지에서
기존 설치 재사용을 선택한다. 공유 폴더 자체, 외부 PostgreSQL DB, DSM 프록시·인증서와 DNS 레코드는 제거 후 유지된다.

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
| DSM 장비 설치 | 부분 확인 (2026-11-30 사용자 보고: `-2` 설치가 관리자 생성 단계까지 진행, 이름 `admin` 예약어로 실패 → `-3`에서 수정) |
| LTS x86_64 수동 설치 권한 검사 | 2026-12-02 실기기에서 `-3`은 마법사에 진입했고, 공개 `-8`은 루트 권한 경고로 차단됐다. `-8`에서 CGI 개별 권한 선언만 제거한 비교용 SPK는 마법사에 진입했다. `-9`에 같은 권한 구성을 적용했다. |
| **DSM 장비 시작·중지·업그레이드·제거, 웹 로그인** | **미검증** |
| `postinst` 시점에 공유 폴더 링크(`/var/packages/<id>/shares/`)가 존재하는지 | 확인 (위 설치가 공유 폴더 단계를 통과) |
| 마법사 값이 `wizard_*` 환경 변수로 `postinst`에 전달되는지, `password` 항목 표시 | 확인 (위 설치에서 입력한 이름이 `postinst`에 도달) |
| `postinst`의 `migrate` 실제 실행 | 확인으로 추정 (실패 지점이 그다음 단계인 관리자 생성) |
| `postinst`의 `admin user create` 성공 | 미검증 (예약어가 아닌 이름으로 재설치 필요) |
| PostgreSQL 선택 마법사, 연결 및 최초 설치 | 미검증 (DSM 장비에서 확인 필요) |
| 인스턴스 관리자 로그인·생성·재시작, 프록시 연결, 설정 복원 | 미검증 (DSM 장비에서 확인 필요) |
| LAN 설치, CNAME 두 개를 통한 외부 HTTPS 접속, 인스턴스별 확인 및 clone URL | 미검증 (실제 DNS와 외부 네트워크에서 확인 필요) |
| Git Server의 git 경로 `/var/packages/Git/target/bin` | 미검증 (없으면 시작 시 명확한 오류) |
| `.sc` 파일의 쉼표 구분 다중 포트 표기 | 미검증 (spksrc 관례를 따름) |
| GPG 판정: 종료 코드 0, `GOODSIG` 존재, 만료·폐기·오류 상태 거부, `VALIDSIG` 주 키 지문 일치 | 코드 반영, 실제 서명으로 `make lock --refresh` 재검증 |
| 로고 라이선스(CC BY-SA 4.0, Caesar Schinas) | 확인 (Forgejo governance `branding/README.md`, `src/icons/ATTRIBUTION.md`) |
