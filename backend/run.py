"""
run.py — entry point for the news automation.
Usage:
    python run.py              # Full app (API + 24/7 scheduler + dashboard)
    python run.py --run-once   # One workflow run, then exit (cron mode)
    python run.py --init-db    # Init DB and exit
    python run.py --migrate    # Run upgrade migration SQL
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# headlines contain characters such as the rupee sign; a redirected Windows
# console would otherwise fail to log them
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

import uvicorn

from app.api import create_app
from app.config import get_settings
from app.database import check_db_connection, init_db
from app.utils import get_logger

logger = get_logger("run")
settings = get_settings()


def main() -> None:
    parser = argparse.ArgumentParser(description="News Automation")
    parser.add_argument("--run-once",      action="store_true", help="Run the news workflow once and exit")
    parser.add_argument("--init-db",       action="store_true")
    parser.add_argument("--migrate",       action="store_true",
                        help="Apply upgrade_migration.sql")
    args = parser.parse_args()

    if args.migrate:
        _run_migration()
        sys.exit(0)

    if args.init_db or args.run_once:
        if not check_db_connection():
            logger.error("Cannot connect to database")
            sys.exit(1)
        init_db()
        if args.run_once:
            from app.automation import workflow
            logger.info(f"Run result: {workflow.run('manual')}")
        else:
            logger.info("Database tables ready")
        sys.exit(0)

    app = create_app()
    app_port = int(os.environ.get("PORT", settings.app_port))
    logger.info(f"Dashboard: http://{settings.app_host}:{app_port}/ (env={settings.app_env})")

    # uvicorn handles SIGINT / SIGTERM and runs the app's shutdown hook
    uvicorn.run(
        app,
        host=settings.app_host,
        port=app_port,
        log_level="debug" if settings.debug else "info",
        access_log=settings.debug,
        workers=1,
    )


def _run_migration() -> None:
    """Apply the upgrade SQL migration."""
    import pymysql
    s = get_settings()

    migration_file = Path(__file__).parent.parent / "deployment/scripts/upgrade_migration.sql"
    if not migration_file.exists():
        logger.error(f"Migration file not found: {migration_file}")
        return

    sql = migration_file.read_text()
    try:
        conn = pymysql.connect(
            host=s.db_host, port=s.db_port, user=s.db_user,
            password=s.db_password, database=s.db_name,
        )
        with conn.cursor() as cur:
            for stmt in sql.split(";"):
                stmt = stmt.strip()
                if stmt and not stmt.startswith("--"):
                    try:
                        cur.execute(stmt)
                    except Exception as e:
                        logger.warning(f"Statement warning: {e}")
        conn.commit()
        conn.close()
        logger.info("Migration completed successfully")
    except Exception as exc:
        logger.error(f"Migration failed: {exc}")


if __name__ == "__main__":
    main()
