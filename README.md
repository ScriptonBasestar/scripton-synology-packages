# scripton-synology-packages

Synology DSM 7.2 이상에서 Forgejo, PostgreSQL, Valkey를 설치하고 관리하는 SPK 패키지입니다.

## 제공 패키지

| 패키지 ID | 표시 이름 | 업스트림 버전 | 채널 | 포트 | 아키텍처 |
| --- | --- | --- | --- | --- | --- |
| `scripton-forgejo-lts` | Scripton Forgejo LTS | 15.0.14 | LTS | HTTP 8630, SSH 8631 | x86_64, aarch64 |
| `scripton-forgejo-stable` | Scripton Forgejo Stable | 17.0.4 | stable | HTTP 8635, SSH 8636 | x86_64, aarch64 |
| `scripton-postgresql` | PostgreSQL | 15~19 (기본 19) | stable | 기본 5433 (NAS 내부 접속만) | x86_64, aarch64 |
| `scripton-valkey` | Scripton Valkey | 8.1.1 | stable | 127.0.0.1:6379 | x86_64, aarch64 |

표는 이 소스 트리의 신규 설치 기본값입니다. 배포된 버전과 지원 아키텍처는
[릴리스](https://github.com/ScriptonBasestar/scripton-synology-packages/releases)에서 확인하세요.
DSM 최소 빌드는 `7.2-64570`입니다. 기존 설치의 포트와 공유 폴더는 먼저 확인하세요.

## 빠른 시작

- **개인 Git 서버만 필요하면** Git Server와 Forgejo LTS를 설치하세요. 설치 마법사에서
  SQLite와 내장 캐시·세션을 사용하면 별도 DB나 캐시 패키지 없이 시작할 수 있습니다.
- **PostgreSQL과 Valkey를 함께 쓰려면** Git Server, PostgreSQL, Valkey를 먼저 설치하고
  실행하세요. Forgejo에서 `postgres-auto`와 대상 인스턴스, Valkey 자동 연결을 선택하세요.
  [세 패키지 연결과 복구](docs/nas-setup.md)에서 확인 순서를 안내합니다.
- **DB 또는 캐시만 필요하면** 해당 패키지만 설치하세요. PostgreSQL과 Valkey는 NAS 내부
  접속용입니다. 다른 패키지와 공유 폴더를 함께 쓰지 마세요.

## NAS에 설치: 패키지 센터 소스

1. DSM에서 **패키지 센터 → 설정 → 패키지 소스 → 추가**를 엽니다.
2. 이름은 `Scripton`으로 정하고 NAS 아키텍처에 맞는 위치를 입력합니다.
   - `x86_64` — `https://synology.scripton.cloud/x86_64/index.json`
   - `aarch64` — `https://synology.scripton.cloud/aarch64/index.json`
3. 커뮤니티 탭에서 패키지를 선택하고 아래의 패키지별 안내를 따라 설치합니다.

이 소스의 DSM 등록과 설치는 실기기 미검증입니다. 등록되지 않으면 아래 수동 설치를 이용하세요.

## NAS에 설치: 수동

1. [Releases](https://github.com/ScriptonBasestar/scripton-synology-packages/releases)에서 원하는 채널의 SPK를 받습니다.
   NAS에 SSH로 접속해 `uname -m`을 실행하고, 결과와 같은 아키텍처 파일을 고릅니다.

   | `uname -m` | CPU | 예시 모델 | 파일 |
   | --- | --- | --- | --- |
   | `x86_64` | Intel/AMD | DS920+, DS224+, DS1522+ | `*_x86_64-*.spk` |
   | `aarch64` | ARM 64비트 | DS223, DS124, DS223j | `*_aarch64-*.spk` |

   32비트 ARM(`armv7l`) 모델은 지원하지 않습니다. 아키텍처가 맞지 않으면 패키지 센터가
   "DiskStation의 플랫폼에서 지원되지 않거나 현재 DSM 버전과 호환되지 않습니다"라며 설치를 거부합니다.
2. 파일의 출처와 릴리스에 게시된 SHA-256을 확인한 뒤 DSM `패키지 센터 → 수동 설치`로 업로드합니다. 서명되지 않은 서드파티 패키지라는 경고가 나옵니다.
3. 설치 마법사를 진행합니다.
   이미 데이터가 있는 경우 사용자 가이드에서 재사용 조건을 먼저 확인하세요.

## 설치 후 사용과 복구

| 패키지 | 처음 확인할 곳 | 상세 안내 |
|---|---|---|
| Forgejo | LAN 직접 접속은 `http://<NAS>:8630/`에서 설치 시 만든 관리자로 로그인합니다. Stable 기본 포트는 8635입니다. | [최초 설정](docs/forgejo.md#최초-설정) · [연결 검사](docs/forgejo.md#서비스-진단과-기동-복구) · [백업](docs/forgejo.md#백업) |
| PostgreSQL | DSM Manager에서 `primary`의 실제 버전과 포트를 확인합니다. | [설치와 재설치](docs/postgresql.md#설치와-재설치) · [앱 DB 생성](docs/postgresql.md#애플리케이션-db-만들기) · [백업과 복원](docs/postgresql.md#백업과-복원) |
| Valkey | DSM Manager에서 실행 상태, 연결 수와 메모리 사용량을 확인합니다. | [첫 설치](docs/valkey.md#첫-설치) · [Forgejo 연결](docs/valkey.md#forgejo-자동-연결) · [저장과 복구](docs/valkey.md#저장과-복구) |

기존 패키지를 교체하거나 제거하기 전에 DB와 파일을 백업하고 복구 가능한지 확인하세요.
이 소스의 최신 빌드는 실제 NAS에서 전체 설치와 복원을 검증하지 않았습니다.

## 개발자 문서

[빌드와 기여](docs/development.md) · [구조](docs/architecture.md) · [매니페스트](docs/package-manifest.md) · [릴리스](docs/release.md)

## 라이선스

패키지된 업스트림 소프트웨어는 각자의 라이선스를 따릅니다.

- Forgejo: GPL-3.0-or-later (`packages/forgejo/LICENSE`). 소스는 해당 버전의 Codeberg 릴리스에서 받을 수 있습니다.
- PostgreSQL: PostgreSQL License (`packages/postgresql/LICENSE`). 동봉한 Debian 패키지는 각자의 라이선스(GPL·LGPL 포함)를
  따르며, 전문은 SPK 안 `usr/share/doc/<패키지>/copyright`, 대응 소스 링크는 릴리스 노트에 있습니다.
