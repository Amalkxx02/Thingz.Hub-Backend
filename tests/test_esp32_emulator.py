from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

import main
from app.module.devices import crud as device_crud
from app.module.things import crud as thing_crud
from app.module.things.schemas import EdgeThingzRequest
from scripts.esp32_emulator import (
    DEFAULT_THINGS,
    ESP32State,
    build_ws_url,
    parse_args,
    register_things,
    verify_edge_device,
)


def test_emulator_state_and_url_helpers() -> None:
    assert (
        build_ws_url("http://127.0.0.1:8000/", "/api/v1")
        == "ws://127.0.0.1:8000/api/v1/websocket/device"
    )
    assert (
        build_ws_url("https://api.thingzhub.io", "/api/v1")
        == "wss://api.thingzhub.io/api/v1/websocket/device"
    )

    # All default emulated things match backend EdgeThingzRequest schema
    validated = [EdgeThingzRequest(**item) for item in DEFAULT_THINGS]
    assert len(validated) == len(DEFAULT_THINGS)

    state = ESP32State()
    telemetry = state.next_telemetry()
    assert isinstance(telemetry["temp"], float)
    assert isinstance(telemetry["uptime_sec"], int)
    assert len(telemetry["accel"]) == 3
    assert state.apply_command("led", True) == {"status": "active-led"}
    assert state.apply_command("rgb_strip", {"r": 10, "g": 20, "b": 30}) == {
        "rgb_strip": {"r": 10, "g": 20, "b": 30}
    }

    args = parse_args(["--device-id", str(uuid4()), "--api-key", "thz_abc"])
    assert args.type == "node"


@pytest.mark.asyncio
async def test_emulator_handshake_and_thing_registration_against_app(
    client, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    device_id = str(uuid4())
    api_key = "thz_test_api_key_1234567890"

    monkeypatch.setattr(
        device_crud,
        "get_device_auth_by_api_key",
        AsyncMock(return_value=SimpleNamespace(id=uuid4() if False else __import__("uuid").UUID(device_id), type=1)),
    )
    monkeypatch.setattr(device_crud, "update_device", AsyncMock())
    monkeypatch.setattr(thing_crud, "add_thingz", AsyncMock())

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        session_token = await verify_edge_device(
            async_client,
            "/api/v1",
            device_id,
            api_key,
            1,
            "AA:BB:CC:DD:EE:01",
            "esp32-emu-1.0.0",
            "192.168.1.50",
        )
        assert fake_cache.store[device_id] == session_token
        await register_things(async_client, "/api/v1", device_id, session_token)
