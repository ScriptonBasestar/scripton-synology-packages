# Forgejo 운영 안내

먼저 [채널별 포트와 설치 구성](../../docs/forgejo.md#채널)을 확인하세요.
같은 NAS에서 여러 저장소 서비스를 분리하려면
[인스턴스와 접속 주소 설정](../../docs/forgejo.md#용도별-인스턴스와-외부-주소)을 참고하세요.

- **기본 설치**는 SQLite를 사용합니다. [최초 설정](../../docs/forgejo.md#최초-설정) 후
  [기동 확인](../../docs/forgejo.md#기동-확인) 절차를 따르세요.
- **PostgreSQL 사용 시** 인스턴스마다 [전용 DB와 계정](../../docs/postgresql.md#forgejo-연결)을 먼저 준비하세요.
- **이전이나 업데이트 전** [백업 범위](../../docs/forgejo.md#백업)를 확인하세요. 외부 DB는 별도로 백업합니다.
- **캐시와 세션** 설정에서 Valkey를 지원하는 버전은 [서비스 시작 순서](../valkey/README.md)를 확인하세요.
