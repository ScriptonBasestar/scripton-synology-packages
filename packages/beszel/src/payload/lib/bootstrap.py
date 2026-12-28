"""Initialize Beszel offline. Never repair or reset an existing installation."""

import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def run_private(args, env, message):
    result = subprocess.run(
        args,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )
    require(result.returncode == 0, message)


def verify_accounts(database, email):
    require(database.is_file() and database.stat().st_size, "Missing Hub database")
    db = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        for table in ("users", "_superusers"):
            require(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone(),
                "Missing Hub account table",
            )
            query = "SELECT lower(email) FROM " + table + " WHERE length(password)>0"
            if table == "users":
                query += " AND role='admin' AND verified=1"
            accounts = {row[0] for row in db.execute(query) if row[0]}
            require(
                accounts and (not email or email.lower() in accounts),
                "Missing Beszel administrator or PocketBase superuser",
            )
            require(
                not db.execute("SELECT 1 FROM " + table + " WHERE lower(email)='_@b.b'").fetchone(),
                "Temporary administrator is not permitted",
            )
    finally:
        db.close()


def main():
    mode, folder, binary = sys.argv[1:]
    share = Path(folder)
    data = share / "beszel_data"
    key = data / "id_ed25519"
    marker = data / ".initialized"
    email = os.environ.pop("wizard_admin_email", "")
    password = os.environ.pop("wizard_admin_password", "")
    if mode == "install":
        mode = os.environ.get("wizard_install_mode")
    require(mode in ("fresh", "reuse"), "Select a new installation or reuse")
    env = {"PATH": os.environ["PATH"], "HOME": str(data)}
    if mode == "fresh":
        require(
            re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) and email.lower() != "_@b.b",
            "A valid administrator email is required",
        )
        require(
            re.fullmatch(r"[!-~]{12,72}", password),
            "Use 12 to 72 printable ASCII characters without spaces",
        )
        for item in share.iterdir():
            require(
                item.name in ("@eaDir", "#recycle") and not item.is_symlink() and item.is_dir(),
                "New installation requires an empty dedicated share",
            )
        data.mkdir(mode=0o700)
        run_private(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "beszel", "-f", str(key)],
            env,
            "Cannot create the Hub key",
        )
        run_private(
            [binary, "migrate", "up", "--dir", str(data)],
            dict(env, BESZEL_HUB_USER_EMAIL=email, BESZEL_HUB_USER_PASSWORD=password),
            "Offline Beszel setup failed. Check the email and preserve partial data.",
        )
    else:
        require(not email and not password, "Leave both credentials blank when reusing data")
        require(
            data.is_dir()
            and not data.is_symlink()
            and marker.is_file()
            and not marker.is_symlink(),
            "Incomplete installation. Restore the original share.",
        )
    require(not any(item.is_symlink() for item in data.iterdir()), "Unexpected link in Hub data")
    require(key.is_file() and key.stat().st_size, "Missing Hub key")
    run_private(["ssh-keygen", "-y", "-P", "", "-f", str(key)], env, "Invalid Hub key")
    verify_accounts(data / "data.db", email)
    if mode == "fresh":
        marker.touch(mode=0o600, exist_ok=False)


if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        sys.exit(
            "Cannot verify the Hub files, database or offline setup. Check the dedicated share."
        )
