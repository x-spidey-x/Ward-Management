from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder

from .services import realtime


class ConnectionManager:
    """Keeps the nurse-station browsers connected and pushes live alerts to them.
    Every message also goes to Supabase Realtime (as a notice without patient data) for
    hosted dashboards that cannot hold a WebSocket, e.g. on Vercel."""

    def __init__(self) -> None:
        self.active: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active.append(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active:
            self.active.remove(websocket)

    async def broadcast(self, message: dict) -> None:
        # Alerts contain datetimes, which send_json cannot encode: before this, every push failed
        # silently and the nurse page only updated through its 10 s polling.
        message = jsonable_encoder(message)
        for ws in list(self.active):
            try:
                await ws.send_json(message)
            except Exception:
                self.disconnect(ws)
        await realtime.publish(message.get("event", "message"), realtime.notice(message))


manager = ConnectionManager()
