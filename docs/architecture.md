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

## 검증 상태

빌드와 패키지 내부 검사는 DSM 설치·기동 검증과 구분한다.
[Forgejo](forgejo.md#검증-상태) · [PostgreSQL](postgresql.md#검증-상태) · [Valkey](valkey.md)
