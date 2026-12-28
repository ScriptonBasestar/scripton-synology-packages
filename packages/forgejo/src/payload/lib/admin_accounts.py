"""Access Forgejo administrator accounts through its instance-specific CLI."""

import os
import re
import subprocess

_HEADER = ("ID", "Username", "Email", "IsActive")
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}\Z")


class AdminError(Exception):
    pass


def command(root, config, work, arguments):
    binary = os.path.join(root, "target", "bin", "forgejo")
    home = os.path.join(work, "home") if "/instances/" in work else os.path.join(root, "var")
    env = {
        "PATH": "/var/packages/Git/target/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": home,
        "USER": os.environ.get("USER", ""),
    }
    try:
        return subprocess.run(
            [binary, "admin", "user", *arguments, "--config", config, "--work-path", work],
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise AdminError("Forgejo 관리자 명령을 실행할 수 없습니다.") from error


def list_admins(root, config, work):
    result = command(root, config, work, ["list", "--admin"])
    if result.returncode:
        raise AdminError("관리자 계정을 조회하지 못했습니다. 데이터베이스 연결을 확인하세요.")
    lines = result.stdout.decode("utf-8", "strict").splitlines()
    headers = [index for index, line in enumerate(lines) if tuple(line.split()) == _HEADER]
    if len(headers) != 1:
        raise AdminError("Forgejo 관리자 계정 목록의 형식을 확인할 수 없습니다.")
    index = headers[0]
    accounts = []
    for line in lines[index + 1:]:
        if not line.strip():
            continue
        fields = line.split()
        if (len(fields) != 4 or not fields[0].isdigit()
                or not _USERNAME.fullmatch(fields[1]) or fields[3] not in ("true", "false")):
            raise AdminError("Forgejo 관리자 계정 목록의 형식을 확인할 수 없습니다.")
        accounts.append({"id": fields[0], "name": fields[1], "email": fields[2],
                         "active": fields[3] == "true"})
    return accounts


def change_password(root, config, work, name, password):
    accounts = list_admins(root, config, work)
    if not any(account["name"] == name for account in accounts):
        raise AdminError("선택한 계정이 현재 이 인스턴스의 관리자가 아닙니다.")
    # Forgejo 15/17 only accept the password as an argument. It is visible to
    # local process inspection for the duration of this command.
    result = command(root, config, work, [
        "change-password", "--username", name, "--password", password,
        "--must-change-password=true",
    ])
    if result.returncode:
        raise AdminError("비밀번호를 변경하지 못했습니다. Forgejo의 비밀번호 정책을 확인하세요.")
