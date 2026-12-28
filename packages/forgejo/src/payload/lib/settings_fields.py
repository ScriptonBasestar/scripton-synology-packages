"""Public Forgejo fields shared by forms, advanced editing and settings history."""

FIELDS = {
    "ROOT_URL": ("외부 URL", "http 또는 https로 시작하는 외부 접속 주소입니다."),
    "DOMAIN": ("도메인", "외부 URL에서 자동으로 가져옵니다."),
    "SSH_DOMAIN": ("SSH 도메인", "비워 두면 외부 URL의 도메인을 사용합니다."),
    "HTTP_ADDR": (
        "HTTP 수신 주소",
        "같은 NAS의 프록시는 127.0.0.1, 외부 프록시나 직접 접속은 0.0.0.0을 사용합니다.",
    ),
    "HTTP_PORT": ("HTTP 포트", "인스턴스에 할당된 포트입니다. 읽기 전용입니다."),
    "DISABLE_REGISTRATION": ("회원 가입 차단", "true로 설정하면 신규 회원 가입을 차단합니다."),
    "REQUIRE_SIGNIN_VIEW": ("열람 시 로그인 요구", "true로 설정하면 열람에 로그인이 필요합니다."),
}


# The only service fields exposed here are boolean policies. Server fields
# derived from a URL or allocated by the instance manager stay read-only.
SERVICE = ("DISABLE_REGISTRATION", "REQUIRE_SIGNIN_VIEW")
SERVER = tuple(key for key in FIELDS if key not in SERVICE)
EDITABLE = {
    "server": ("ROOT_URL", "SSH_DOMAIN", "HTTP_ADDR"),
    "service": SERVICE,
}
