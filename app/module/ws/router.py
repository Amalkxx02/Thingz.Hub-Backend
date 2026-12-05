import json
import math
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect, WebSocketException, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.dependencies import get_ws_authenticated_user_id, verify_ws_device_session
from app.core.database import get_session_maker
from app.core.ws_manager import ws_manager
from app.module.devices import crud as device_crud
from app.module.things import crud as thing_crud
from app.module.things.schemas import DataType, ThingType

router = APIRouter()


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_valid_value_for_data_type(data_type: int, value: Any) -> bool:
    if data_type == DataType.INT:
        return isinstance(value, int) and not isinstance(value, bool)
    if data_type == DataType.FLOAT:
        return _is_finite_number(value)
    if data_type == DataType.BOOL:
        return isinstance(value, bool)
    if data_type == DataType.VECTOR3:
        if isinstance(value, (list, tuple)) and len(value) == 3:
            return all(_is_finite_number(v) for v in value)
        if isinstance(value, dict) and set(value.keys()) == {"x", "y", "z"}:
            return all(_is_finite_number(value[k]) for k in ("x", "y", "z"))
        return False
    if data_type == DataType.STRING:
        return isinstance(value, str)
    if data_type == DataType.DICT:
        return isinstance(value, dict)
    return False


async def _load_device_thing_map(
    session_maker: async_sessionmaker[AsyncSession], device_id: UUID
) -> tuple[
    dict[tuple[str, str], tuple[UUID, bool, int]],
    dict[str, tuple[UUID, bool, int]],
]:
    async with session_maker() as db:
        things = await thing_crud.get_things_by_device_id_raw(db, device_id)

    by_slug: dict[tuple[str, str], tuple[UUID, bool, int]] = {}
    by_id: dict[str, tuple[UUID, bool, int]] = {}
    for item in things or []:
        hw_addr = item.hardware_address or "0"
        entry = (item.id, bool(item.is_active), int(item.data_type))
        by_slug[(item.slug, hw_addr)] = entry
        by_id[str(item.id)] = entry
    return by_slug, by_id


def _extract_readings(payload: dict[str, Any]) -> list[tuple[str, str, Any]]:
    """Normalize supported telemetry payload shapes into (key, hw_address, value) tuples."""
    if isinstance(payload.get("readings"), list):
        extracted: list[tuple[str, str, Any]] = []
        for entry in payload["readings"]:
            if not isinstance(entry, dict) or "value" not in entry:
                continue
            key = entry.get("thing_id") or entry.get("slug")
            if not key:
                continue
            hw_addr = str(entry.get("hardware_address") or "0")
            extracted.append((str(key), hw_addr, entry["value"]))
        return extracted

    if isinstance(payload.get("data"), dict):
        hw_addr = str(payload.get("hardware_address") or "0")
        return [(str(k), hw_addr, v) for k, v in payload["data"].items()]

    ignored_keys = {"event", "type", "hardware_address"}
    return [
        (str(k), str(payload.get("hardware_address") or "0"), v)
        for k, v in payload.items()
        if k not in ignored_keys
    ]


@router.websocket("/client")
async def data_handle_client(
    ws: WebSocket,
    user_id: UUID = Depends(get_ws_authenticated_user_id),
    session_maker: async_sessionmaker[AsyncSession] = Depends(get_session_maker),
):
    """Dashboard WebSocket: receives live telemetry and sends actuator commands."""
    await ws_manager.connect_client(user_id, ws)
    online_devices = [
        str(dev_id)
        for dev_id, owner_id in ws_manager.device_owners.items()
        if owner_id == user_id
    ]
    await ws.send_json({"event": "connected", "online_devices": online_devices})

    try:
        while True:
            raw_text = await ws.receive_text()
            try:
                payload = json.loads(raw_text)
            except json.JSONDecodeError:
                await ws.send_json({"event": "error", "detail": "Invalid JSON payload"})
                continue

            if not isinstance(payload, dict):
                await ws.send_json(
                    {"event": "error", "detail": "Payload must be a JSON object"}
                )
                continue

            if payload.get("type") == "ping" or payload.get("event") == "ping":
                await ws.send_json({"event": "pong"})
                continue

            raw_thing_id = payload.get("thing_id")
            if not raw_thing_id or "value" not in payload:
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": "Command requires 'thing_id' and 'value'",
                    }
                )
                continue

            try:
                thing_id = UUID(str(raw_thing_id))
            except ValueError:
                await ws.send_json({"event": "error", "detail": "Invalid thing_id UUID"})
                continue

            async with session_maker() as db:
                row = await thing_crud.get_thing_with_device(db, thing_id, user_id)

            if not row:
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": "Thing not found or unauthorized",
                        "thing_id": str(thing_id),
                    }
                )
                continue

            thing, device = row
            if device.is_revoked:
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": "Target device is revoked",
                        "thing_id": str(thing_id),
                    }
                )
                continue

            if not thing.is_active:
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": "Target thing is inactive",
                        "thing_id": str(thing_id),
                    }
                )
                continue

            if thing.thing_type == ThingType.SENSOR:
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": "Cannot send command to a read-only sensor",
                        "thing_id": str(thing_id),
                    }
                )
                continue

            if not _is_valid_value_for_data_type(thing.data_type, payload["value"]):
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": f"Invalid value for data_type {thing.data_type}",
                        "thing_id": str(thing_id),
                    }
                )
                continue

            delivered = await ws_manager.send_to_device(
                device.id,
                {
                    "event": "command",
                    "thing_id": str(thing.id),
                    "slug": thing.slug,
                    "hardware_address": thing.hardware_address or "0",
                    "data_type": thing.data_type,
                    "value": payload["value"],
                },
            )
            if not delivered:
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": "Device is offline",
                        "thing_id": str(thing_id),
                    }
                )
                continue

            await ws.send_json(
                {
                    "event": "command_ack",
                    "thing_id": str(thing.id),
                    "delivered": True,
                }
            )

    except WebSocketDisconnect:
        ws_manager.disconnect_client(user_id, ws)


@router.websocket("/device")
async def data_handle_device(
    ws: WebSocket,
    device_id: UUID = Depends(verify_ws_device_session),
    session_maker: async_sessionmaker[AsyncSession] = Depends(get_session_maker),
):
    """Edge Device WebSocket: streams telemetry to owner clients and receives commands."""
    async with session_maker() as db:
        device = await device_crud.get_only_by_device_id(db, device_id)

    if not device or device.is_revoked:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Device not found or revoked",
        )

    user_id = device.user_id
    by_slug, by_id = await _load_device_thing_map(session_maker, device_id)
    await ws_manager.connect_device(device_id, user_id, ws)

    try:
        while True:
            raw_text = await ws.receive_text()
            try:
                payload = json.loads(raw_text)
            except json.JSONDecodeError:
                await ws.send_json({"event": "error", "detail": "Invalid JSON payload"})
                continue

            if not isinstance(payload, dict):
                await ws.send_json(
                    {"event": "error", "detail": "Payload must be a JSON object"}
                )
                continue

            if payload.get("type") == "ping" or payload.get("event") == "ping":
                await ws.send_json({"event": "pong"})
                continue

            readings = _extract_readings(payload)
            if not readings:
                continue

            outbound_data: dict[str, Any] = {}
            invalid_keys: list[str] = []
            refreshed = False

            for key, hw_addr, value in readings:
                entry = by_slug.get((key, hw_addr)) or by_id.get(key)
                if entry is None and not refreshed:
                    by_slug, by_id = await _load_device_thing_map(
                        session_maker, device_id
                    )
                    refreshed = True
                    entry = by_slug.get((key, hw_addr)) or by_id.get(key)

                if entry is None:
                    continue

                thing_uuid, is_active, data_type = entry
                if not is_active:
                    continue

                if not _is_valid_value_for_data_type(data_type, value):
                    invalid_keys.append(key)
                    continue

                outbound_data[str(thing_uuid)] = value

            if invalid_keys:
                await ws.send_json(
                    {
                        "event": "error",
                        "detail": "Invalid value type for registered thing(s)",
                        "keys": invalid_keys,
                    }
                )

            if outbound_data:
                await ws_manager.send_to_user(
                    user_id,
                    {
                        "event": "telemetry",
                        "device_id": str(device_id),
                        "data": outbound_data,
                    },
                )

    except WebSocketDisconnect:
        owner_id = ws_manager.unregister_device(device_id)
        if owner_id is not None:
            await ws_manager.send_to_user(
                owner_id,
                {
                    "event": "device_status",
                    "device_id": str(device_id),
                    "online": False,
                },
            )
