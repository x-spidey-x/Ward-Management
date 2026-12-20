"""Local PC log: an append-only copy of every inventory, bed and clinical change, kept on disk.

Requirement: "log data locally (... on a local PC for inventory and bed management)".
The database is the main store. This file log is a second copy, on the ward PC, so that the
history survives if the database is lost, corrupted or unreachable (O4, F6).

Format: one JSON object per line (JSON Lines), one file per UTC day:
    <LOCAL_LOG_DIR>/ward_events-YYYY-MM-DD.jsonl
Each line: {"ts": "...Z", "category": "inventory", "action": "adjust_stock", "user_id": 3, "detail": "..."}

Rules:
- Audit actions are written to the file BEFORE the AuditLog row; every line is flushed and fsync'ed.
- Writing the log must never break a request: errors are reported to the Python logger only.
"""
import json
import logging
import os
import threading
from datetime import date
from pathlib import Path
from typing import Any, Iterator, Optional

from .config import LOCAL_LOG_DIR
from .timeutil import utcnow

logger = logging.getLogger("ward.local_log")
_lock = threading.Lock()

# Which part of the ward an action belongs to. Unknown actions go to "system".
CATEGORIES = {
    "inventory": {"create_item", "adjust_stock", "dispense"},
    "bed": {"create_building", "create_ward", "create_bed", "set_bed_status",
            "admit_patient", "transfer_bed", "discharge"},
    "patient": {"create_patient", "update_patient", "add_guardian", "create_prescription",
                "create_appointment", "appointment_status"},
    "alert": {"alert_created", "alert_repeat", "alert_acknowledged", "alert_resolved"},
    "user": {"register", "login", "create_user", "set_user_active"},
    "device": {"device_online"},
}


def category_for(action: str) -> str:
    for name, actions in CATEGORIES.items():
        if action in actions:
            return name
    return "system"


def log_dir() -> Path:
    return Path(LOCAL_LOG_DIR)


def file_for(day: date) -> Path:
    return log_dir() / f"ward_events-{day.isoformat()}.jsonl"


def write_event(action: str, detail: str = "", user_id: Optional[int] = None, **extra: Any) -> bool:
    """Appends one event to today's log file. Returns False (and never raises) if it could not."""
    now = utcnow()
    record = {
        "ts": now.isoformat(timespec="milliseconds") + "Z",
        "category": category_for(action),
        "action": action,
        "user_id": user_id,
        "detail": detail,
    }
    record.update(extra)
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    try:
        with _lock:
            log_dir().mkdir(parents=True, exist_ok=True)
            with open(file_for(now.date()), "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
        return True
    except OSError as exc:  # disk full, folder not writable, ...
        logger.error("Local log write failed (%s): %s", exc, line.strip())
        return False


def available_days() -> list:
    """Dates (YYYY-MM-DD) that have a log file, newest first."""
    if not log_dir().is_dir():
        return []
    days = [p.stem.removeprefix("ward_events-") for p in log_dir().glob("ward_events-*.jsonl")]
    return sorted(days, reverse=True)


def read_events(day: date, category: str = "") -> Iterator[dict]:
    """Reads one day's events. Skips a damaged line (e.g. cut off by a power failure)."""
    path = file_for(day)
    if not path.is_file():
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not category or event.get("category") == category:
                yield event
