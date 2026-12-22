# scripton-synology-packages

Synology DSM 7용 패키지(`.spk`)를 만들어 DSM 패키지 센터로 공급하는 저장소입니다.
외부 오픈소스(Forgejo, PostgreSQL)와 Scripton 자체 제품(nd-stack, gitrump, sigdock — 완성되는 순서로 추가)을
같은 방식으로 패키징합니다.

## 제공 패키지

| 패키지 ID | 표시 이름 | 업스트림 버전 | 채널 | 포트 | 아키텍처 |
| --- | --- | --- | --- | --- | --- |
| `scripton-forgejo-lts` | Scripton Forgejo LTS | 15.0.14 | LTS | HTTP 8630, SSH 8631 | x86_64, aarch64 |
| `scripton-forgejo-stable` | Scripton Forgejo Stable | 17.0.4 | stable | HTTP 8635, SSH 8636 | x86_64, aarch64 |
| `scripton-postgresql` | PostgreSQL | 15~19 (기본 19) | stable | 기본 5433 (NAS 내부 접속만) | x86_64, aarch64 |

- 최소 DSM: 7.2 (`7.2-64570`)
- Forgejo의 의존 패키지: Synology **Git Server** (패키지 센터에서 자동 설치)
- SynoCommunity의 `forgejo` 패키지와 ID·사용자·포트가 달라 함께 설치해도 충돌하지 않습니다.
- PostgreSQL 패키지는 아직 실제 NAS에 설치해 확인하지 않았습니다. 접속·백업·업그레이드: [docs/postgresql.md](docs/postgresql.md)

정확한 목록은 `make list`가 정본입니다.

## 빠른 시작

요구 사항: [uv](https://docs.astral.sh/uv/), `gpg`(lock 시 서명 검증), `shellcheck`(lint).

```sh
make validate                           # 매니페스트·템플릿·lock 정합성 검사 (네트워크 없음)
make build PKG=forgejo                  # 모든 채널·아키텍처 SPK → dist/
make build PKG=forgejo CHANNEL=lts ARCH=aarch64
make build PKG=postgresql
make lock PKG=forgejo                   # 버전 변경 후: 업스트림 다운로드·서명 검증·해시 고정
make lock PKG=postgresql REFRESH=1      # apt 방식: 동봉 패키지를 최신으로 다시 선택
make lint                               # ruff + shellcheck
```

## NAS에 설치: 패키지 센터 소스

1. 패키지 센터 → 설정 → 일반 → 신뢰 수준을 **모든 게시자**로 바꿉니다(코드 서명이 아직 없습니다).
2. 패키지 센터 → 설정 → 패키지 소스 → 추가. 이름은 `Scripton`, 위치는 NAS의 `uname -m` 결과에 맞춰 입력합니다.
   - `x86_64`: `https://synology.scripton.cloud/x86_64/index.json`
   - `aarch64`: `https://synology.scripton.cloud/aarch64/index.json`
3. 패키지 센터의 커뮤니티 탭에서 설치합니다. 새 릴리스가 나오면 업데이트 알림이 옵니다.
   마법사 입력: Forgejo는 아래 수동 설치의 3–4단계, PostgreSQL은 [docs/postgresql.md](docs/postgresql.md#설치와-재설치).

이 소스로 DSM 장비에서 등록·설치해 보는 검증은 아직 하지 않았습니다([docs/release.md](docs/release.md#패키지-센터-소스-github-pages)).

## NAS에 설치: 수동

1. [Releases](https://github.com/ScriptonBasestar/scripton-synology-packages/releases)에서 원하는 채널의 SPK를 받습니다.
   NAS에 SSH로 접속해 `uname -m`을 실행하고, 결과와 같은 아키텍처 파일을 고릅니다.

   | `uname -m` | CPU | 예시 모델 | 파일 |
   | --- | --- | --- | --- |
   | `x86_64` | Intel/AMD | DS920+, DS224+, DS1522+ | `*_x86_64-*.spk` |
   | `aarch64` | ARM 64비트 | DS223, DS124, DS223j | `*_aarch64-*.spk` |

   32비트 ARM(`armv7l`) 모델은 지원하지 않습니다. 아키텍처가 맞지 않으면 패키지 센터가
   "DiskStation의 플랫폼에서 지원되지 않거나 현재 DSM 버전과 호환되지 않습니다"라며 설치를 거부합니다.
2. DSM `패키지 센터 → 수동 설치`로 업로드합니다. 서명되지 않은 서드파티 패키지라는 경고가 나옵니다.
3. (Forgejo) 마법사에서 데이터용 **전용** 공유 폴더와 관리자 계정(사용자 이름·이메일·비밀번호 10자 이상)을 입력합니다.
   기본 공유 폴더 `scripton-forgejo`와 사용할 채널 폴더(`lts/` 또는 `stable/`)를 미리 만듭니다.
   패키지 계정은 공유 루트를 통과하고 자기 채널에만 읽고 쓸 수 있도록 권한을 설정합니다. 다른 채널 접근은 허용하지 않습니다.
   기존 루트 설치를 새 LTS로 덮어쓰지 마세요. [경로와 권한](docs/forgejo.md)을 먼저 확인합니다.
   관리자 이름으로 `admin`, `user`, `api` 같은 Forgejo 예약어는 쓸 수 없습니다(예: `siteadmin`). 규칙: [docs/forgejo.md](docs/forgejo.md).
4. 설치 후 `http://<NAS>:8630/`(Stable은 8635)에 접속해 관리자 계정으로 로그인합니다. 웹 설치 화면은 열리지 않습니다.

PostgreSQL 새 설치에서는 전용 공유 폴더와 포트를 선택하고 `postgres` 비밀번호(12자 이상)를 입력합니다. 신규 인스턴스는 기본적으로 19의 최신 번들 마이너를 추적합니다. 기존 클러스터는 데이터와 계정을 재사용합니다. [버전 선택](docs/postgresql.md#새-설치와-마이너-선택) · [접속 방법](docs/postgresql.md#명령-실행)

패키지를 제거해도 공유 폴더는 남고, 데이터를 보존하고 같은 폴더와 채널로 재설치하면 기존 데이터와 설정(Forgejo `app.ini`,
PostgreSQL 클러스터와 설정 파일)을 그대로 씁니다.

## 문서

- [docs/architecture.md](docs/architecture.md) — 구조, 설계 결정, 로드맵
- [docs/package-manifest.md](docs/package-manifest.md) — `package.toml`·소스 트리 계약, 새 패키지 추가 방법
- [docs/forgejo.md](docs/forgejo.md) — Forgejo 패키지 운영(채널, 업그레이드, 백업, 검증 상태)
- PostgreSQL 운영 — [버전 선택](docs/postgresql.md#새-설치와-마이너-선택) · [이관 절차](docs/postgresql.md#업그레이드) · [중단 후 복구](docs/postgresql.md#이관-중단-시-복구) · [검증 상태](docs/postgresql.md#검증-상태)
- DSM 화면 개발 — [설계·기술 스택](docs/package-manager-ui.md) · [설치 마법사](docs/package-wizard.md) · [관리 화면 구현](docs/package-manager-screen.md)
- [docs/release.md](docs/release.md) — GitHub Release 발행, 업스트림 자동 업데이트

## 라이선스

패키지된 업스트림 소프트웨어는 각자의 라이선스를 따릅니다.

- Forgejo: GPL-3.0-or-later (`packages/forgejo/LICENSE`). 소스는 해당 버전의 Codeberg 릴리스에서 받을 수 있습니다.
- PostgreSQL: PostgreSQL License (`packages/postgresql/LICENSE`). 동봉한 Debian 패키지는 각자의 라이선스(GPL·LGPL 포함)를
  따르며, 전문은 SPK 안 `usr/share/doc/<패키지>/copyright`, 대응 소스 링크는 릴리스 노트에 있습니다.
