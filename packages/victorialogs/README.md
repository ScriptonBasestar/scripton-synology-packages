# VictoriaLogs 설치 준비

VictoriaLogs는 로그를 저장하고 LogsQL로 검색하는 서비스입니다. DSM 공유 폴더와
보관 기간을 선택하는 마법사 및 권한 설정을 준비했습니다. 현재 설치 가능한 SPK는 없습니다.

[공식 v1.57.0 릴리스](https://github.com/VictoriaMetrics/VictoriaLogs/releases/tag/v1.57.0)는
Linux amd64와 arm64용 압축 파일과 체크섬을 제공합니다. 이 저장소의 검증 방식에 필요한
GPG 분리 서명은 확인되지 않았습니다. [소스 태그와 커밋](AGENTS.md#source-build-assessment)의
서명은 확인했지만, 공식 릴리스 키 확인과 [소스 빌드 검증](../../docs/architecture.md#소스-빌드-도입-검토)이 남아 있습니다.

## 예정된 설치와 보관 정책

- 새 설치에는 빈 전용 공유 폴더를 선택합니다. 기본 이름은 `scripton-victorialogs`입니다.
  로그에는 민감한 정보가 포함될 수 있으므로 패키지 계정과 신뢰하는 관리자만 접근하도록 제한하세요.
- 새 설치에서 보관 기간을 7일, 14일, 30일 중 고릅니다. 기본값은 7일입니다.
  보관 기간보다 오래된 로그는 자동으로 삭제되며, 해당 기간을 벗어난 과거 로그는 수집할 수 없습니다.
  [보관 정책](https://docs.victoriametrics.com/victorialogs/#retention)
- 재설치할 때는 **기존 데이터 사용**과 원래 공유 폴더를 선택합니다. 기존 보관 기간을 유지합니다.
  백업은 서비스가 완전히 멈춘 상태에서 공유 폴더의 `victorialogs/` 전체를 NAS 밖에 복사합니다.
  복원할 때는 같은 시점의 데이터와 보관 설정을 함께 사용합니다.

## 설치 후 확인할 항목

NAS 내부의 `http://127.0.0.1:8658`에서 `/health`의 HTTP 200 응답을 확인합니다.
테스트용 JSON 로그를 `/insert/jsonline`에 보내고 `/select/vmui`에서 검색합니다.
재시작 뒤 같은 로그를 다시 조회해 저장 상태를 확인합니다.
[로그 수집](https://docs.victoriametrics.com/victorialogs/data-ingestion/)
[검색 화면](https://docs.victoriametrics.com/victorialogs/querying/#web-ui)

기본 구성은 NAS 내부에서 별도 인증 없이 접속할 수 있습니다. 외부에서 접근하려면
HTTPS와 인증을 적용한 역방향 프록시를 사용하고 수집·검색 경로별 접근 권한을 제한하세요.
관리용 `/internal/` 경로는 외부에 공개하지 마세요.
