import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
except ImportError:
    pass

SECRET_KEY = os.getenv("SECRET_KEY", "change-this-secret-in-production")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "480"))


def normalize_database_url(url: str) -> str:
    """Accepts the PostgreSQL URL forms hosts hand out and always selects psycopg2, the driver
    in requirements.txt. psycopg2 also has no automatic prepared statements, which Supabase's
    transaction pooler (port 6543) does not support. Removes Prisma/Vercel-only query options
    (pgbouncer, supa) that psycopg2 rejects."""
    url = url.strip()
    for prefix in ("postgres://", "postgresql://", "postgresql+psycopg://", "postgresql+psycopg2://"):
        if url.startswith(prefix):
            url = "postgresql+psycopg2://" + url[len(prefix):]
            break
    if url.startswith("postgresql+psycopg2://") and "?" in url:
        base, query = url.split("?", 1)
        kept = [p for p in query.split("&") if p and p.split("=", 1)[0] not in ("pgbouncer", "supa")]
        url = base + ("?" + "&".join(kept) if kept else "")
    return url


DATABASE_URL = normalize_database_url(os.getenv("DATABASE_URL", "sqlite:///./ward.db"))
# Set SEED_DEMO_DATA=1 to create the demo data on startup when the database has no admin user
# (for hosted demos where you cannot run `python -m app.seed` against the database).
SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "").strip().lower() in ("1", "true", "yes")
ESCALATION_SECONDS = int(os.getenv("ESCALATION_SECONDS", "60"))
# Local PC log (JSON Lines, one file per day) for inventory, bed and clinical changes. See app/local_log.py.
LOCAL_LOG_DIR = os.getenv("LOCAL_LOG_DIR", str(Path(__file__).resolve().parents[1] / "logs"))
