"""Physical, copy-mode upgrade using the exact old and new PGDG runtime libraries."""

import os
import shlex
import subprocess
import tempfile
from pathlib import Path


def _commands(bindir, directory):
    # pg_upgrade invokes tools from both releases. Each exec must load that
    # release's libpq and other libraries, including for pg_ctl's children.
    root = bindir.parents[4]
    multiarch = "@MULTIARCH@"
    libraries = os.pathsep.join(str(root / path / multiarch) for path in ("usr/lib", "lib"))
    directory.mkdir(mode=0o700)
    for binary in bindir.iterdir():
        if binary.is_file() and os.access(binary, os.X_OK):
            script = directory / binary.name
            script.write_text("#!/bin/sh\nexport LD_LIBRARY_PATH=" + shlex.quote(libraries)
                              + "\nexec " + shlex.quote(str(binary)) + ' "$@"\n',
                              encoding="utf-8")
            script.chmod(0o700)
    return directory


def upgrade_copy(old_bin, new_bin, source, target, job_dir, port, stage_callback, *, admin_password):
    """Both clusters must be stopped. Preserve the source and all command diagnostics."""
    job_dir = Path(job_dir)
    if Path(source).resolve() == Path(target).resolve():
        raise ValueError("원본과 대상 데이터 디렉터리가 같습니다.")
    # Keep socket and binary paths short even on deeply nested DSM shares.
    # mkdtemp creates a private directory; command output stays in the job.
    with tempfile.TemporaryDirectory(prefix="pg-up-", dir="/tmp") as sockets, \
            tempfile.TemporaryDirectory(prefix="tools-", dir=job_dir) as tools:
        old = _commands(Path(old_bin), Path(tools) / "old")
        new = _commands(Path(new_bin), Path(tools) / "new")
        args = [str(new / "pg_upgrade"), "-b", str(old), "-B", str(new),
                "-d", str(source), "-D", str(target), "-p", str(port), "-P", str(port),
                "-U", "postgres", "--socketdir", sockets]
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(job_dir),
               "PGPASSWORD": admin_password, "PGCONNECT_TIMEOUT": "10"}
        for phase, flags in (("compatibility-check", ["--check"]), ("copying", [])):
            stage_callback(phase)
            log = job_dir / (phase + ".log")
            fd = os.open(str(log), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as output:
                run = subprocess.run(args + flags, stdin=subprocess.DEVNULL, stdout=output,
                                     stderr=subprocess.STDOUT, cwd=job_dir, env=env)
            if run.returncode:
                raise RuntimeError("pg_upgrade 실패. 작업 로그를 확인하세요. " + log.name)
