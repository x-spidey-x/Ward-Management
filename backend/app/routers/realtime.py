"""Tells the browser how to subscribe to live events on Supabase Realtime.
Only the public anon key is sent; the service key never leaves the server."""
from fastapi import APIRouter, Depends

from .. import config
from ..deps import STAFF, require_roles
from ..models import User
from ..services import realtime

router = APIRouter(prefix="/realtime", tags=["realtime"])


@router.get("/config")
def realtime_config(user: User = Depends(require_roles(*STAFF))):
    if not (realtime.enabled() and config.SUPABASE_ANON_KEY):
        return {"enabled": False}
    return {
        "enabled": True,
        "url": config.SUPABASE_URL,
        "anon_key": config.SUPABASE_ANON_KEY,
        "channel": config.REALTIME_CHANNEL,
    }
