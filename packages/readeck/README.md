# Readeck 설치 준비

Readeck은 웹 문서와 북마크를 저장해 나중에 읽을 수 있는 서비스입니다.
현재 DSM 공유 폴더 선택, 설치 방식과 접근 권한 설정을 준비했습니다.
설치 가능한 SPK는 아직 없습니다.

[공식 0.23.6 릴리스](https://codeberg.org/readeck/readeck/releases/tag/0.23.6)는
Linux amd64와 arm64용 바이너리와 SHA-256 파일을 제공합니다. 배포자 확인에 필요한
GPG 분리 서명이 없어 현재 빌드 도구로 검증할 수 없습니다. Debian sid와 WakeMeOps의
두 아키텍처 목록에서도 Readeck 패키지를 찾지 못했습니다.

## 예정된 설치와 데이터 보관

- 새 설치에는 빈 전용 공유 폴더를 선택합니다. 기본 이름은 `scripton-readeck`입니다.
  SQLite는 NAS의 로컬 저장소에 두고 패키지 계정과 신뢰하는 관리자만 접근하도록 설정합니다.
  [Readeck 설정 안내](https://readeck.org/en/docs/configuration)
- 재설치할 때는 **기존 데이터 사용**을 선택하고 원래 공유 폴더를 지정합니다.
  `readeck/config.toml`의 비밀 키와 `readeck/data/db.sqlite3` 및 저장한 문서를 함께 보존합니다.
- 첫 설치 중 관리자 계정을 만든 뒤 NAS 내부의 `http://127.0.0.1:8662`에서 서비스를
  시작하도록 설계했습니다. 현재 마법사는 저장 위치와 설치 방식만 입력받습니다.
- 백업은 서비스를 중지한 상태에서 공유 폴더의 `readeck/` 전체를 NAS 밖에 복사합니다.
  복원할 때는 설정과 데이터가 같은 시점의 사본인지 확인합니다.
  [백업과 복원 안내](https://readeck.org/en/docs/backups)
