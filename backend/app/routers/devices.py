"""Device registry and heartbeats for the ESP32 boards (bed buttons, wearables, ward gateway).

Each board sends POST /api/devices/heartbeat every 30 s with its own X-Device-Key. The server
stores the status and pushes a `device_status` event to the nurse stations (WebSocket and
Supabase Realtime). Online/offline is worked out from last_seen when read, so no background
worker is needed (Vercel cannot run one). See docs/DEVICE_API.md.
"""
import hashlib
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import local_log
from ..config import DEVICE_OFFLINE_SECONDS
from ..database import get_db
from ..deps import STAFF, require_roles
from ..models import Device, User
from ..schemas import DeviceHeartbeatIn
from ..timeutil import utcnow
from ..utils import bed_location
from ..websocket_manager import manager

router = APIRouter(prefix="/devices", tags=["devices"])

HEARTBEAT_SECONDS = 30
PUBLIC_FIELDS = ("id", "uid", "name", "kind", "node_id", "bed_id", "fw_version", "ip", "rssi", "uptime_s", "battery_pct")


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def device_for_key(db: Session, key: str) -> Optional[Device]:
    return db.scalars(select(Device).where(Device.key_hash == hash_key(key))).first()


def is_online(device: Device, now: Optional[datetime] = None) -> bool:
    if device.last_seen is None:
        return False
    return ((now or utcnow()) - device.last_seen).total_seconds() <= DEVICE_OFFLINE_SECONDS


def device_public(db: Session, device: Device, now: Optional[datetime] = None) -> dict:
    """JSON-safe device status without the key hash and without patient data."""
    now = now or utcnow()
    data = {k: getattr(device, k) for k in PUBLIC_FIELDS}
    location = bed_location(db, device.bed_id) if device.bed_id else {}
    data["bed_number"] = location.get("bed_number")
    data["ward_name"] = location.get("ward_name")
    data["last_seen"] = device.last_seen.isoformat() + "Z" if device.last_seen else None
    data["seconds_since_seen"] = int((now - device.last_seen).total_seconds()) if device.last_seen else None
    data["online"] = is_online(device, now)
    data["offline_after_s"] = DEVICE_OFFLINE_SECONDS
    return data


def mark_seen(device: Device) -> bool:
    """Updates last_seen. Returns True if the device was offline before (it just came back)."""
    came_back = not is_online(device)
    device.last_seen = utcnow()
    return came_back


@router.post("/heartbeat")
async def heartbeat(
    data: DeviceHeartbeatIn,
    x_device_key: str = Header(..., description="Secret key of the device"),
    db: Session = Depends(get_db),
):
    device = device_for_key(db, x_device_key)
    if device is None:
        raise HTTPException(status_code=401, detail="Unknown device key")
    for field in ("rssi", "uptime_s", "fw_version", "ip", "battery_pct"):
        value = getattr(data, field)
        if value is not None:
            setattr(device, field, value)
    came_back = mark_seen(device)
    db.commit()
    if came_back:
        local_log.write_event("device_online", f"{device.uid} online", rssi=device.rssi, fw=device.fw_version)
    out = device_public(db, device)
    await manager.broadcast({"event": "device_status", "device": out})
    return {"status": "ok", "device": device.uid, "heartbeat_s": HEARTBEAT_SECONDS}


@router.get("")
def list_devices(db: Session = Depends(get_db), user: User = Depends(require_roles(*STAFF))):
    now = utcnow()
    devices = db.scalars(select(Device).order_by(Device.kind, Device.uid)).all()
    return [device_public(db, d, now) for d in devices]
