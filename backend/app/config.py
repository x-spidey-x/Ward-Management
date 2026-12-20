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
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./ward.db")
ESCALATION_SECONDS = int(os.getenv("ESCALATION_SECONDS", "60"))
# Local PC log (JSON Lines, one file per day) for inventory, bed and clinical changes. See app/local_log.py.
LOCAL_LOG_DIR = os.getenv("LOCAL_LOG_DIR", str(Path(__file__).resolve().parents[1] / "logs"))
