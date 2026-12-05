from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.module.devices import crud as device_crud
from app.module.things import crud as thing_crud
from app.module.things.schemas import DataType, ThingType
from app.module.tokens import service as token_service


def test_websocket_rejects_unauthenticated_client_and_device(
    client: TestClient,
) -> None:
    with pytest.raises(WebSocketDisconnect) as client_exc:
        with client.websocket_connect("/api/v1/websocket/client?token=invalid-jwt"):
            pass
    assert client_exc.value.code == 1008

    device_id = uuid4()
    with pytest.raises(WebSocketDisconnect) as dev_exc:
        with client.websocket_connect(
            "/api/v1/websocket/device",
            headers={"x-device-id": str(device_id), "x-device-token": "bad-token"},
        ):
            pass
    assert dev_exc.value.code == 1008


def test_websocket_rejects_revoked_device(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    device_id = uuid4()
    user_id = uuid4()
    fake_cache.store[str(device_id)] = "valid-session"

    monkeypatch.setattr(
        device_crud,
        "get_only_by_device_id",
        AsyncMock(
            return_value=SimpleNamespace(
                id=device_id, user_id=user_id, is_revoked=True, is_active=False
            )
        ),
    )

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(
            "/api/v1/websocket/device",
            headers={"x-device-id": str(device_id), "x-device-token": "valid-session"},
        ):
            pass
    assert exc_info.value.code == 1008


def test_live_telemetry_and_commands_relay_and_revocation_disconnect(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    user_id = uuid4()
    device_id = uuid4()
    sensor_id = uuid4()
    inactive_sensor_id = uuid4()
    actuator_id = uuid4()

    access_token = token_service.generate_access_token(user_id)
    fake_cache.store[str(device_id)] = "edge-session-token"

    device_obj = SimpleNamespace(
        id=device_id, user_id=user_id, is_revoked=False, is_active=True
    )
    sensor_thing = SimpleNamespace(
        id=sensor_id,
        device_id=device_id,
        slug="temp",
        hardware_address="0",
        thing_type=ThingType.SENSOR,
        data_type=DataType.FLOAT,
        is_active=True,
    )
    inactive_thing = SimpleNamespace(
        id=inactive_sensor_id,
        device_id=device_id,
        slug="disabled_temp",
        hardware_address="0",
        thing_type=ThingType.SENSOR,
        data_type=DataType.FLOAT,
        is_active=False,
    )
    actuator_thing = SimpleNamespace(
        id=actuator_id,
        device_id=device_id,
        slug="relay_1",
        hardware_address="0",
        thing_type=ThingType.ACTUATOR,
        data_type=DataType.BOOL,
        is_active=True,
    )

    monkeypatch.setattr(
        device_crud, "get_only_by_device_id", AsyncMock(return_value=device_obj)
    )
    monkeypatch.setattr(
        thing_crud,
        "get_things_by_device_id_raw",
        AsyncMock(return_value=[sensor_thing, inactive_thing, actuator_thing]),
    )

    async def fake_get_thing_with_device(db, thing_id, owner_id):
        if owner_id != user_id:
            return None
        if thing_id == sensor_id:
            return (sensor_thing, device_obj)
        if thing_id == actuator_id:
            return (actuator_thing, device_obj)
        return None

    monkeypatch.setattr(
        thing_crud, "get_thing_with_device", fake_get_thing_with_device
    )

    with client.websocket_connect(
        f"/api/v1/websocket/client?token={access_token}"
    ) as client_ws:
        connected_msg = client_ws.receive_json()
        assert connected_msg == {"event": "connected", "online_devices": []}

        # Ping/pong check on client WS
        client_ws.send_json({"type": "ping"})
        assert client_ws.receive_json() == {"event": "pong"}

        # Command while device is offline returns error
        client_ws.send_json({"thing_id": str(actuator_id), "value": True})
        offline_err = client_ws.receive_json()
        assert offline_err["event"] == "error"
        assert offline_err["detail"] == "Device is offline"

        with client.websocket_connect(
            "/api/v1/websocket/device",
            headers={
                "x-device-id": str(device_id),
                "x-device-token": "edge-session-token",
            },
        ) as device_ws:
            status_online = client_ws.receive_json()
            assert status_online == {
                "event": "device_status",
                "device_id": str(device_id),
                "online": True,
            }

            # 1. Edge sends telemetry (active sensor relayed, inactive ignored)
            device_ws.send_json({"temp": 25.4, "disabled_temp": 99.9})
            telemetry_msg = client_ws.receive_json()
            assert telemetry_msg == {
                "event": "telemetry",
                "device_id": str(device_id),
                "data": {str(sensor_id): 25.4},
            }

            # 2. Client sends command to read-only sensor -> rejected
            client_ws.send_json({"thing_id": str(sensor_id), "value": 10})
            sensor_err = client_ws.receive_json()
            assert sensor_err["event"] == "error"
            assert "read-only sensor" in sensor_err["detail"]

            # 3. Client sends command to actuator -> relayed to edge + acked to client
            client_ws.send_json({"thing_id": str(actuator_id), "value": True})
            edge_cmd = device_ws.receive_json()
            assert edge_cmd == {
                "event": "command",
                "thing_id": str(actuator_id),
                "slug": "relay_1",
                "hardware_address": "0",
                "data_type": DataType.BOOL,
                "value": True,
            }
            ack_msg = client_ws.receive_json()
            assert ack_msg == {
                "event": "command_ack",
                "thing_id": str(actuator_id),
                "delivered": True,
            }

            # 4. Revoking device evicts cache and disconnects live edge WS
            monkeypatch.setattr(
                device_crud, "revoke_device", AsyncMock(return_value=True)
            )
            rev_res = client.patch(
                f"/api/v1/devices/client/{device_id}/revoke",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            assert rev_res.status_code == 200
            assert str(device_id) not in fake_cache.store

            status_offline = client_ws.receive_json()
            assert status_offline == {
                "event": "device_status",
                "device_id": str(device_id),
                "online": False,
            }
