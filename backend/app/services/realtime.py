"""Live push to hosted dashboards through Supabase Realtime (broadcast).

Vercel cannot keep the nurse station's WebSocket open, so every event that
websocket_manager.broadcast() sends is also published here as a short NOTICE on one
Supabase channel. The browser subscribes with the public anon key and then fetches the
details from our own API with the nurse's login.

Privacy rule: the anon key is public, so anyone could listen to (or post on) this channel.
Notices therefore carry NO patient data: alert id/status/bed id only, and device status
(signal, uptime, battery). A fake notice only makes dashboards re-fetch, which is harmless.

Not in the alert's critical path: a failed publish is logged and the request continues.
"""
import asyncio
import json
import logging
import urllib.request
from typing import Optional

from .. import config

logger = logging.getLogger("ward.realtime")

TIMEOUT_S = 2.5
ALERT_FIELDS = ("id", "status", "bed_id", "source")


def enabled() -> bool:
    return bool(config.SUPABASE_URL and (config.SUPABASE_SERVICE_KEY or config.SUPABASE_ANON_KEY))


def notice(message: dict) -> dict:
    """Strips a WebSocket message down to what may travel over the public channel."""
    out = {}
    alert = message.get("alert")
    if isinstance(alert, dict):
        out["alert"] = {k: alert.get(k) for k in ALERT_FIELDS}
    device = message.get("device")
    if isinstance(device, dict):
        out["device"] = device  # device_public() output: no keys, no patient data
    return out


def _post(event: str, payload: dict) -> None:
    key = config.SUPABASE_SERVICE_KEY or config.SUPABASE_ANON_KEY
    headers = {"Content-Type": "application/json", "apikey": key}
    if key.startswith("eyJ"):  # legacy JWT keys also go in Authorization; new sb_* keys must not
        headers["Authorization"] = "Bearer " + key
    body = {"messages": [{"topic": config.REALTIME_CHANNEL, "event": event, "payload": payload}]}
    request = urllib.request.Request(
        config.SUPABASE_URL + "/realtime/v1/api/broadcast",
        data=json.dumps(body, default=str).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        response.read()


async def publish(event: str, payload: Optional[dict] = None) -> bool:
    """Publishes one notice. Returns False (never raises) when off or when Supabase fails."""
    if not enabled():
        return False
    try:
        await asyncio.to_thread(_post, event, payload or {})
        return True
    except Exception as exc:  # network, 4xx/5xx, timeout
        logger.warning("Supabase Realtime publish of %s failed: %s", event, exc)
        return False
