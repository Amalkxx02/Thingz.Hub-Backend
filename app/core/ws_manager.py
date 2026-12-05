from uuid import UUID
from fastapi import WebSocket


class ConnectionManager:
    """Tracks live dashboard client and edge device WebSocket connections."""

    def __init__(self) -> None:
        self.connected_clients: dict[UUID, set[WebSocket]] = {}
        self.connected_devices: dict[UUID, WebSocket] = {}
        self.device_owners: dict[UUID, UUID] = {}

    async def connect_client(self, user_id: UUID, ws: WebSocket) -> None:
        await ws.accept()
        self.connected_clients.setdefault(user_id, set()).add(ws)

    def disconnect_client(self, user_id: UUID, ws: WebSocket) -> None:
        sockets = self.connected_clients.get(user_id)
        if not sockets:
            return
        sockets.discard(ws)
        if not sockets:
            self.connected_clients.pop(user_id, None)

    async def connect_device(self, device_id: UUID, user_id: UUID, ws: WebSocket) -> None:
        existing = self.connected_devices.get(device_id)
        if existing is not None and existing is not ws:
            try:
                await existing.close(code=1000, reason="Replaced by new connection")
            except Exception:
                pass

        await ws.accept()
        self.connected_devices[device_id] = ws
        self.device_owners[device_id] = user_id
        await self.send_to_user(
            user_id,
            {"event": "device_status", "device_id": str(device_id), "online": True},
        )

    def unregister_device(self, device_id: UUID) -> UUID | None:
        self.connected_devices.pop(device_id, None)
        return self.device_owners.pop(device_id, None)

    async def disconnect_device(
        self, device_id: UUID, code: int = 1000, reason: str = "Device disconnected"
    ) -> None:
        ws = self.connected_devices.pop(device_id, None)
        user_id = self.device_owners.pop(device_id, None)
        if ws is not None:
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                pass
        if user_id is not None:
            await self.send_to_user(
                user_id,
                {
                    "event": "device_status",
                    "device_id": str(device_id),
                    "online": False,
                },
            )

    async def send_to_user(self, user_id: UUID, payload: dict) -> int:
        sockets = list(self.connected_clients.get(user_id, ()))
        sent = 0
        for ws in sockets:
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                self.disconnect_client(user_id, ws)
        return sent

    async def send_to_device(self, device_id: UUID, payload: dict) -> bool:
        ws = self.connected_devices.get(device_id)
        if ws is None:
            return False
        try:
            await ws.send_json(payload)
            return True
        except Exception:
            self.unregister_device(device_id)
            return False


ws_manager = ConnectionManager()
