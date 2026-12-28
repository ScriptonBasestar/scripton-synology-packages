# 아키텍처

[설치 및 사용](../README.md) · [빌드 예시](development.md)

## 목표와 범위

`spkbuild`는 DSM 7.2 이상을 대상으로 Forgejo, PostgreSQL, Valkey의 SPK를 조립한다.
패키지별 설정과 데이터는 마법사에서 지정한 별도 공유 폴더에 보관한다.

## 빌드와 실행 구조

| 패키지 | 입력 | 실행 환경 |
|---|---|---|
| Forgejo | 서명된 공식 Linux 바이너리 | 채널별 패키지 ID와 실행 계정, Git Server 사용 |
| PostgreSQL | PGDG와 Debian bookworm 패키지 | 한 SPK에 여러 버전을 동봉하고 인스턴스별 런타임 선택 |
| Valkey | Debian trixie 패키지 | 전용 로더와 라이브러리를 동봉하며 NAS 로컬 주소에서 수신 |

설치 스크립트와 서비스는 DSM 패키지 계정으로 실행한다. 매니페스트의 ID·포트 검사는
저장소 내부 중복을 확인한다. NAS에 별도로 설치한 서비스의 포트까지 예약하지는 않는다.

잠금 단계에서 서명에 사용된 주 키 지문을 고정된 지문과 대조한다. 빌드는 잠금 파일의
SHA-256으로 다운로드한 입력을 확인한다. 같은 입력을 재현할 수 있도록 USTAR와 고정
uid/gid, `SOURCE_DATE_EPOCH` 또는 HEAD 커밋 시각, 고정 gzip 헤더를 사용한다.

## 디렉터리

```
packages/<name>/package.toml        매니페스트 (docs/package-manifest.md)
packages/<name>/upstream.lock.json  검증된 업스트림 산출물 해시 (make lock이 생성, 커밋 대상)
packages/<name>/LICENSE             업스트림 라이선스 원문 (SPK에 포함)
packages/<name>/src/                scripts/ conf/ wizard/ payload/ icons/
src/spkbuild/                       빌드 도구
  manifest, apt_manifest, tomltable   package.toml 로더
  upstream, apt, debversion           서명 검증, lock, 다운로드, Debian 버전 비교
  deb, elf, assemble                  .deb 해제, ELF 검사, SPK 조립
  updates, notes, catalog, cli        업데이트 감지, 릴리스 노트, 패키지 소스 색인, 명령
pages/index.html                    패키지 센터 소스 안내 페이지 (GitHub Pages 루트)
build/                              다운로드 캐시·작업 디렉터리 (git 무시)
dist/                               빌드 산출물 SPK (git 무시)
```

## 빌드 흐름

1. `make lock` (네트워크) — 고정 키로 GPG 검증 → `upstream.lock.json` 갱신
   - `release`: 산출물과 분리 서명 다운로드 → 검증 → `.sha256` 교차 확인
   - `apt`: `Release` 서명 검증 → `Packages` 색인 → 선택한 `.deb`
2. `make validate` — 매니페스트, 템플릿 렌더링, conf/wizard JSON, 아이콘·라이선스, ID·포트 중복, lock 정합성 (오프라인)
3. `make build` — 산출물을 lock 해시로 확인(캐시에 없으면 다운로드) → 해제(`apt`는 payload 선택과 ELF 검사)
   → `package.tgz`·INFO·SPK 조립 → `dist/`

## 소스 빌드 도입 검토

SPK 조립은 `release`와 `apt`를 지원한다. [소스 입력 검증과 잠금](development.md#서명된-소스-입력-확인)은
별도 명령으로 구현했다. 소스 입력 잠금은 스키마 1을 사용하며 기존 `upstream.lock.json`의
스키마 2와 분리한다. VictoriaLogs의 격리 빌드와 대상별 실행 파일 해시 비교까지 구현했다.
공식 서명 권한 확인 전에는 소스 빌드를 차단한다. UI와 SPK 비교, DSM 검증은 후속 단계다.

### 첫 적용 후보

2026-12-28 기준으로 **VictoriaLogs 커뮤니티 단일 서버**를 우선 검토한다.
서명된 트리에 Go 의존성과 웹 UI가 포함되어 별도의 프런트엔드 빌드 없이
두 아키텍처의 입력을 비교할 수 있다. 정식 릴리스 서명 권한은 독립적으로 확인해야 한다.

| 후보 | 소스 출처 확인 결과 | 추가로 고정할 입력 |
|---|---|---|
| [VictoriaLogs v1.57.0](../packages/victorialogs/AGENTS.md#source-build-assessment) | 태그와 커밋의 OpenPGP 서명 일치 | Go, 아키텍처별 GCC·시스템 라이브러리, 버전 문자열 |
| [Mailpit v1.35.1](../packages/mailpit/AGENTS.md#source-build-assessment) | 주석 태그와 커밋 모두 서명 미확인 | Go, Node.js, npm 의존성, 웹 UI, 라이선스 고지 생성기 |
| [Memos 26.11.3](../packages/memos/AGENTS.md#source-build-assessment) | 경량 태그가 서명 없는 커밋을 참조 | Go, Node.js, pnpm 의존성, 웹 UI, 버전과 커밋 값 |

### 검증 순서와 중단 조건

1. **소스 신뢰 설정**. 공식 저장소와 릴리스 서명 주 키 지문을 별도 경로로 확인해 등록한다.
   태그에서 발견한 키나 작성자 프로필의 키를 자동 등록하지 않는다. 격리한 키링에서
   태그 이름, 서명, 대상 커밋과 트리 연결을 확인한다. 첫 적용은 태그와 커밋 모두
   승인된 주 키로 검증할 수 있는 경우로 제한한다. 서명 오류, 기존 태그 이동,
   미확인 하위 저장소나 외부 파일 참조가 있으면 잠금을 생성하지 않는다.
2. **입력 잠금**. 공통 잠금 정보에 저장소·태그·객체 ID·서명 지문과 소스 보관본의
   SHA-256을 기록한다. 원본 Git 객체도 보관해 재검증한다. 아키텍처별로 빌더 이미지
   다이제스트, 컴파일러와 의존성 파일의 출처·해시, 빌드 설정과 고정 시각을 기록한다.
   패키지별로 허용된 빌드 절차만 선택한다. 인덱스에서 읽은 명령은 실행하지 않는다.
   잠금 형식을 명시적으로 버전 관리하고 기존 스키마 2의 판정은 그대로 유지한다.
3. **격리 빌드**. 검증된 입력만 읽을 수 있는 임시 환경에서 네트워크와 자격 증명 없이
   빌드한다. Go는 자동 도구체인 다운로드를 끄고 동봉된 의존성을 사용한다.
   누락된 입력을 온라인으로 보충하지 않는다. 작업 경로, 시스템 시각, Git 작업 트리
   상태가 바이너리에 들어가지 않도록 경로와 버전 주입 값을 고정한다.
4. **재현성 판정**. 아키텍처마다 서로 다른 빈 경로에서 동일한 입력으로 두 번 빌드한다.
   각 아키텍처 안에서 실행 파일과 UI 파일의 SHA-256을 비교하고 불일치하면 중단한다.
   ELF 아키텍처·동적 의존성·라이선스 고지를 확인한 뒤 기존 SPK 조립 경로를 사용한다.
   고정 시각으로 만든 SPK도 비교한다. 자체 빌드 간 일치, 공식 바이너리와의 일치,
   DSM 실기 동작은 별도 결과로 기록한다.

## 검증 상태

빌드와 패키지 내부 검사는 DSM 설치·기동 검증과 구분한다.
[Forgejo](forgejo.md#검증-상태) · [PostgreSQL](postgresql.md#검증-상태) · [Valkey](valkey.md)
