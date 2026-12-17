"""
Run the app against a LOCAL database.

    python run_local.py                  start the dashboard
    python run_local.py --copy-logins    refresh the logins, e.g. after a password change

Plain `python run.py` uses backend/.env, which points at the live server.
This launcher overrides that: the app only ever uses the local database.

First run: creates the local database `nseflow_local` (table structure from the
SQL dump), leaves the scheduler off and copies the existing admin / editor
logins from the .env database, so you sign in with the account you already have.
That copy is the only contact with the live server, and it only reads.
The LOCAL_DB_* values in .env are used to reach the local MySQL / MariaDB.
"""

import os
import re
import runpy
import sys
from pathlib import Path

import pymysql
from dotenv import dotenv_values
from pymysql.constants import CLIENT

BACKEND = Path(__file__).resolve().parent
SCHEMA = BACKEND.parent / "stock_database_filse_online_data_8_16.sql"
DB_NAME = "nseflow_local"
LOCAL_HOSTS = ("localhost", "127.0.0.1")


def main() -> None:
    env = dotenv_values(BACKEND / ".env")
    if (env.get("LOCAL_DB_HOST") or "localhost") not in LOCAL_HOSTS:
        sys.exit("LOCAL_DB_HOST in .env is not this computer; refusing to continue.")
    port = int(env.get("LOCAL_DB_PORT") or 3306)
    user = env.get("LOCAL_DB_USER") or "root"
    password = env.get("LOCAL_DB_PASSWORD") or ""

    # set before anything from `app` is imported; these win over .env
    os.environ.update(
        DB_HOST="127.0.0.1", DB_PORT=str(port), DB_NAME=DB_NAME, DB_USER=user, DB_PASSWORD=password,
        APP_ENV="development", APP_HOST="127.0.0.1", APP_PORT=os.getenv("PORT", "8000"), DEBUG="false",
    )
    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))

    _create_database(port, user, password)

    from app.config import get_settings
    settings = get_settings()
    if settings.db_host not in LOCAL_HOSTS or settings.db_name != DB_NAME:
        sys.exit("Local database settings were not applied; refusing to start.")

    from app.database import init_db
    init_db()
    _first_run_settings()
    _copy_local_categories(env, port, user, password)
    if "--copy-logins" in sys.argv:
        _copy_logins(env)
        return
    _ensure_login(env)

    print(f"\nDatabase : {DB_NAME} on 127.0.0.1:{port}  (the live database is NOT used)")
    print(f"Dashboard: http://127.0.0.1:{os.environ['APP_PORT']}/   (press Ctrl+C to stop)\n")
    sys.argv = [str(BACKEND / "run.py")]
    runpy.run_path(str(BACKEND / "run.py"), run_name="__main__")


def _connect(port: int, user: str, password: str, database=None):
    return pymysql.connect(host="127.0.0.1", port=port, user=user, password=password, database=database,
                           charset="utf8mb4", autocommit=True, client_flag=CLIENT.MULTI_STATEMENTS)


def _create_database(port: int, user: str, password: str) -> None:
    try:
        server = _connect(port, user, password)
    except pymysql.err.OperationalError as exc:
        sys.exit(f"Cannot reach the local database server: {exc}\nStart MySQL in the XAMPP Control Panel and try again.")
    if not SCHEMA.is_file():
        sys.exit(f"Schema file not found: {SCHEMA}")
    script = _schema_script(SCHEMA.read_text(encoding="utf-8"))
    with server.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` DEFAULT CHARACTER SET utf8 COLLATE utf8_general_ci")
        cursor.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = %s", (DB_NAME,))
        complete = cursor.fetchone()[0] >= script.count("CREATE TABLE IF NOT EXISTS")
    server.close()
    if complete:
        return
    print(f"Creating local database '{DB_NAME}' from {SCHEMA.name} ...")
    database = _connect(port, user, password, DB_NAME)
    with database.cursor() as cursor:
        cursor.execute(script)
        while cursor.nextset():
            pass
    database.close()


def _schema_script(dump: str) -> str:
    """The dump without its database name, and without the mysql-client-only DELIMITER lines."""
    lines, delimiter = [], ";"
    for line in dump.splitlines():
        if line.startswith(("CREATE DATABASE", "USE ")):
            continue
        if line.startswith("DELIMITER "):
            delimiter = line.split()[1]
            continue
        if delimiter != ";" and line.rstrip().endswith(delimiter):
            line = line.rstrip()[: -len(delimiter)] + ";"
        lines.append(line)
    return "\n".join(lines)


def _first_run_settings() -> None:
    from app.services.settings_service import settings_service
    if settings_service.get("local_setup_done"):
        return
    # nothing is collected and no AI is called until you start it from the dashboard
    settings_service.set("wf1_enabled", "false")
    if os.name == "nt":
        settings_service.set("wf1_browser_channel", "msedge")   # installed with Windows
    settings_service.set("local_setup_done", "true")


def _copy_local_categories(env: dict, port: int, user: str, password: str) -> None:
    """An empty local database borrows the website categories of your older local one, if there is one."""
    source = env.get("LOCAL_DB_NAME") or ""
    if not re.fullmatch(r"\w+", source) or source == DB_NAME:
        return
    connection = _connect(port, user, password, DB_NAME)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM categories")
            if cursor.fetchone()[0]:
                return
            cursor.execute(
                "SELECT a.column_name FROM information_schema.columns a JOIN information_schema.columns b "
                "ON b.table_schema = %s AND b.table_name = 'categories' AND b.column_name = a.column_name "
                "WHERE a.table_schema = %s AND a.table_name = 'categories'", (source, DB_NAME))
            columns = ", ".join(f"`{row[0]}`" for row in cursor.fetchall())
            if columns:
                copied = cursor.execute(f"INSERT IGNORE INTO categories ({columns}) SELECT {columns} FROM `{source}`.categories")
                print(f"Copied {copied} website categories from your local database '{source}'.")
    finally:
        connection.close()


def _ensure_login(env: dict) -> None:
    from sqlalchemy import text

    from app.database import get_db_session
    from app.services.settings_service import settings_service

    if settings_service.get("local_logins_copied"):
        return
    try:
        _copy_logins(env)
    except pymysql.err.MySQLError as exc:
        with get_db_session() as session:
            usable = session.execute(text("SELECT COUNT(*) FROM users WHERE role IN ('admin','editor') AND status = 'active'")).scalar()
        message = f"Could not copy the admin logins from the .env database: {exc}"
        if not usable:
            sys.exit(f"{message}\nCheck your internet connection and the DB_* values in .env, then run again.")
        print(f"{message}\nContinuing with the logins already in the local database.")


def _copy_logins(env: dict) -> None:
    """Read the active admin / editor accounts from the .env database into the local one.

    The source connection is read-only. Only the encrypted password is copied.
    """
    from sqlalchemy import text

    from app.database import get_db_session
    from app.services.settings_service import settings_service

    source = pymysql.connect(
        host=env.get("DB_HOST") or "localhost", port=int(env.get("DB_PORT") or 3306),
        user=env.get("DB_USER") or "root", password=env.get("DB_PASSWORD") or "", database=env.get("DB_NAME"),
        charset="utf8mb4", connect_timeout=15, read_timeout=30, cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with source.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            cursor.execute("SELECT first_name, last_name, username, email, password, role, status FROM users "
                           "WHERE role IN ('admin','editor') AND status = 'active'")
            accounts = cursor.fetchall()
    finally:
        source.close()
    if not accounts:
        sys.exit("The .env database has no active admin or editor account.")

    with get_db_session() as session:
        for account in accounts:
            existing = session.execute(text("SELECT id FROM users WHERE email = :email"), account).scalar()
            if existing:
                session.execute(text("UPDATE users SET password = :password, role = :role, status = :status WHERE id = :id"),
                                {**account, "id": existing})
                continue
            if session.execute(text("SELECT id FROM users WHERE username = :username"), account).scalar():
                account = {**account, "username": f"{account['username'][:48]}-live"}
            session.execute(
                text("INSERT INTO users (first_name, last_name, username, email, password, role, status) "
                     "VALUES (:first_name, :last_name, :username, :email, :password, :role, :status)"),
                account,
            )
    settings_service.set("local_logins_copied", "true")
    print(f"Copied {len(accounts)} admin/editor login(s). Sign in with your existing email and password.")


if __name__ == "__main__":
    main()
