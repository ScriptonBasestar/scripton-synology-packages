"""Product-specific guidance for the shared read-only DSM service manager."""

from dataclasses import dataclass

from .manifest import Channel, Package
from .scenarios import load_scenarios


@dataclass(frozen=True)
class ServiceGuide:
    directory: str
    first_use: str
    recovery: str


GUIDES = {
    "rustfs": ServiceGuide(
        "rustfs",
        "콘솔에 관리자 키로 로그인하고 시험용 버킷을 만드세요. S3 API로 객체를 저장한 뒤 "
        "다시 내려받아 원본과 비교하세요. 단일 노드에는 자체 중복 저장 기능이 없습니다.",
        "objects/의 숨은 메타데이터, 두 키와 ports를 함께 보관하세요. 최초 기동이 중단되면 "
        "원본을 보존하고 초기화 표시를 바꾸지 마세요. 복원 후 해시와 계정별 권한을 확인하세요.",
    ),
    "grafana": ServiceGuide(
        "grafana",
        "admin으로 로그인하세요. VictoriaMetrics를 쓰는 경우 Prometheus 데이터 소스를 "
        "추가하고 Save & test로 연결을 확인한 뒤 Explore에서 지표를 조회하세요.",
        "SQLite 데이터베이스와 암호화 키, 플러그인을 함께 보관하세요. 복원 후 대시보드와 "
        "데이터 소스 연결을 확인하세요.",
    ),
    "beszel": ServiceGuide(
        "beszel_data",
        "Hub에 로그인하고 에이전트를 등록하세요. 연결 상태와 최근 자원 사용량을 확인하세요. "
        "초기 가입 화면이 나오면 접근을 제한하고 기존 관리자 설정을 확인하세요.",
        "데이터베이스, SSH 개인 키와 .initialized를 함께 보관하세요. 복원 후 기존 에이전트의 "
        "연결을 확인하세요. 완료 표시를 임의로 만들지 마세요.",
    ),
    "miniflux": ServiceGuide(
        "miniflux",
        "전용 PostgreSQL 인스턴스가 실행 중인지 확인하세요. 관리자 계정으로 로그인하고 "
        "공개 피드를 하나 추가해 새 글을 확인하세요.",
        "공유 폴더와 별도 전용 DB를 같은 시점에 백업하세요. 복원 전에 DB 소유자와 접속 "
        "권한을 확인하고 복원 후 기존 구독 목록을 대조하세요.",
    ),
    "gatus": ServiceGuide(
        "gatus",
        "대시보드에서 1분 뒤 자체 점검 결과를 확인하세요. 초기 대시보드는 NAS 내부에서 "
        "인증 없이 열립니다. 외부 접속을 설정하기 전에 인증과 접근 제한을 적용하세요.",
        "config.yaml과 SQLite 이력을 함께 보관하세요. 복원 후 설정 문법, 포트와 기존 "
        "점검 기록을 확인하세요.",
    ),
    "ntfy": ServiceGuide(
        "ntfy",
        "관리자로 같은 주제를 구독하고 시험 알림을 보내 수신을 확인하세요. 자동화에는 "
        "필요한 주제의 권한만 가진 별도 계정을 사용하세요.",
        "설정과 사용자 DB, 캐시를 함께 보관하세요. 복원 후 기존 사용자로 로그인하고 "
        "주제별 권한을 확인하세요.",
    ),
    "victoriametrics": ServiceGuide(
        "victoriametrics",
        "수집기에서 /api/v1/write로 지표를 전송한 뒤 /api/v1/query에서 값과 시각을 확인하세요. "
        "metrics 계정은 조회와 쓰기를 모두 허용합니다.",
        "지표 저장소와 비밀번호 파일, .initialized를 함께 보관하세요. 복원 후 기존 지표를 "
        "조회하고 인증 없는 쿼리가 거부되는지 확인하세요.",
    ),
    "zot": ServiceGuide(
        "zot",
        "인증된 클라이언트로 시험용 OCI 이미지를 올리고 다시 내려받으세요. "
        "인증 요청 응답만으로 로그인 성공을 판단할 수 없습니다.",
        "이미지와 메타데이터, 계정 해시, 설정을 함께 보관하세요. 복원 후 로그인하고 "
        "기존 이미지를 조회하세요.",
    ),
}


def profile(pkg: Package, ch: Channel) -> dict:
    """Use the same ports and health contract as the package and archive checks."""
    cases = load_scenarios(pkg)
    if ch.mode != "service" or not cases.health_path:
        raise ValueError(f"{pkg.name}: service manager requires an HTTP service")
    endpoints = [
        (
            "S3 API" if pkg.name == "rustfs" else "HTTP",
            ch.ports["http"],
            cases.health_path,
            cases.health_status or 200,
        )
    ]
    if pkg.name == "rustfs":
        endpoints.append(("콘솔", ch.ports["console"], "/rustfs/console/health", 200))
    return {
        "directory": GUIDES[pkg.name].directory,
        "endpoints": endpoints,
        "configured_ports": pkg.name == "rustfs",
    }
