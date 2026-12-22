# 아키텍처

## 목표와 범위

- **1단계(현재)**: DSM 7.2+용 `.spk`를 재현 가능하게 빌드한다. 패키지는 Forgejo와 PostgreSQL(신규 인스턴스 기본 19).
- **확장**: 공개 패키지 저장소(spkrepo 호환 피드)로 DSM 패키지 센터에 소스로 등록하고,
  Scripton 자체 제품(nd-stack, gitrump, sigdock)을 완성되는 순서로 추가한다.

## 핵심 결정

| 결정 | 선택 | 근거 |
| --- | --- | --- |
| 빌드 방식 | 업스트림이 **서명해 배포하는 바이너리 재패키징** (spksrc 포크 안 함) | 크로스 툴체인(spksrc는 Docker + 아키텍처별 toolchain)을 유지할 이유가 없다. 업스트림 형태에 따라 `release`(정적 바이너리)와 `apt`(`.deb` 묶음) 두 방식을 둔다. |
| `release` 방식 | Forgejo의 **공식 정적 바이너리** | Forgejo는 정적 링크 linux-amd64/arm64 바이너리를 GPG 서명과 함께 배포한다. 자체 제품도 각 저장소 CI가 바이너리를 만들면 같은 경로로 들어온다. |
| `apt` 방식 | PostgreSQL은 **PGDG bookworm `.deb` + Debian bookworm 공유 라이브러리** | 서버·확장·라이브러리 묶음이라 단일 바이너리가 없다. PGDG와 Debian은 서명된 저장소로 배포한다. 확인한 x86_64 NAS(DSM 7.2.2)의 glibc 2.36이 bookworm과 같아 glibc와 시간대 데이터는 DSM 것을 쓰고 나머지는 동봉한다. 빌드의 ELF 검사가 필요 라이브러리 누락, glibc 버전, 머신 타입을 거부한다. |
| 빌드 도구 | `spkbuild` (Python 표준 라이브러리만, uv 실행) | 외부 의존성 0, 매니페스트 1개 + 소스 트리로 패키지 정의. |
| 신뢰 모델 | `lock` 단계에서만 GPG 검증, `build`는 lock의 SHA-256만 신뢰 | 서명은 고정된 **주 키 지문**(VALIDSIG 11번째 필드)과 대조하므로 서브키 교체에도 견디고, 다른 키만으로 서명된 것은 거부한다. `release`는 산출물 서명과 업스트림 `.sha256`, `apt`는 `Release` 서명 → 색인 해시 → `.deb` 해시를 확인한다. 이미 고정된 URL의 바이트가 바뀌면 오류로 멈춘다. `build`가 대체 위치(아카이브)에서 받은 파일도 같은 해시를 통과해야 한다. |
| 재현성 | USTAR, uid/gid 0, 고정 mtime(`SOURCE_DATE_EPOCH` 또는 HEAD 커밋 시각), gzip 헤더 고정 | 같은 커밋 → 같은 SPK 바이트. 저장소 피드에 올린 파일을 누구나 재검증할 수 있다. |
| 권한 | DSM 7 `run-as: package` (root 없음) | DSM 7은 서드파티 root 실행을 사실상 막는다. 1024 이상 포트를 쓴다(Git SSH는 Forgejo 내장 SSH 서버). |
| 데이터 위치 | 마법사로 고른 **공유 폴더**에 전부(설정·DB·파일·애플리케이션 로그) | DSM은 제거 시 `var/`를 지운다. 공유 폴더는 남으므로 재설치와 볼륨 이전이 단순해진다. `var/`에는 pid와 콘솔 로그만 둔다. 실행 중인 DB의 파일 복사는 일관되지 않으므로 백업 방법은 패키지 문서를 따른다. |
| 채널 | 채널마다 **별도 패키지 ID** (`scripton-forgejo-lts`, `scripton-forgejo-stable`, `scripton-postgresql`) | DSM 패키지 센터에는 채널 개념이 없다. ID를 나누면 동시에 설치할 수 있고, Forgejo는 DSM의 data-share 자원으로 설치 시 선택한 전용 공유 폴더(기본값은 패키지 ID)를 만들고 채널별 계정으로 격리한다. PostgreSQL은 메이저와 독립적인 패키지 ID와 버전을 사용하며 인스턴스 단위로 메이저 버전을 선택하고 이관한다. |
| 포트 | 패키지·채널마다 고유, `validate`가 저장소 전체 중복 검사 | 모든 패키지를 한 NAS에 같이 깔 수 있어야 한다. SynoCommunity forgejo(8620), DSM 자체 PostgreSQL(5432)과 겹치지 않는다. |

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

## 로드맵

1. 현재: Forgejo stable/LTS SPK, PostgreSQL 15~19 통합 SPK
2. (완료) CI에서 `lint`·`validate`·`build`, `master` push마다 채널별 GitHub Release 발행
3. (진행) 정적 패키지 센터 소스: GitHub Pages `synology.scripton.cloud`, 아키텍처별 색인, SPK는 Release에서 다운로드 ([release.md](release.md#패키지-센터-소스-github-pages)). 남은 것: DSM 장비 등록 검증, SPK 코드 서명
4. (완료) 업스트림 변화 매일 감지 → 같은 메이저와 동봉 패키지 변경은 lock 갱신 PR, 새 메이저는 이슈 ([release.md](release.md))
5. 자체 제품(nd-stack, gitrump, sigdock) 추가 — 각 제품 CI가 서명된 정적 바이너리를 릴리스하면 Forgejo와 같은 방식으로 들어온다
6. (후속) Forgejo의 DSM 패키지 센터 무인 업데이트 지원 여부를 실기기에서 확인한다. 사용자가 미리 지정한 경로에 백업이 성공하고 추가 입력이 필요 없는 경우를 대상으로 한다.

## 검증 상태

자세한 항목은 [forgejo.md](forgejo.md#검증-상태)와 [postgresql.md](postgresql.md#검증-상태)에 있다.
요약: 빌드·정적 검사는 통과했고, **실제 DSM 장비 설치는 아직 검증하지 않았다**.
