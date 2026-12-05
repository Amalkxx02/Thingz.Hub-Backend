from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core import security
from app.module.devices import crud as device_crud
from app.module.things import crud as thing_crud
from app.module.tokens import service as token_service


def test_client_device_lifecycle(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = uuid4()
    device_id = uuid4()
    access = token_service.generate_access_token(user_id)
    headers = {"Authorization": f"Bearer {access}"}

    monkeypatch.setattr(device_crud, "create_device", AsyncMock(return_value=device_id))
    reg_res = client.post(
        "/api/v1/devices/client",
        json={"name": "Living Room Hub", "type": 0},
        headers=headers,
    )
    assert reg_res.status_code == 201
    assert reg_res.json()["device_id"] == str(device_id)
    assert reg_res.json()["api_key"].startswith("thz_")

    monkeypatch.setattr(
        device_crud,
        "list_devices_by_user_id",
        AsyncMock(
            return_value=[
                SimpleNamespace(
                    id=device_id,
                    name="Living Room Hub",
                    type=0,
                    is_revoked=False,
                    is_active=True,
                    is_registered=True,
                )
            ]
        ),
    )
    list_res = client.get("/api/v1/devices/client", headers=headers)
    assert list_res.status_code == 200
    assert len(list_res.json()) == 1
    assert list_res.json()[0]["id"] == str(device_id)

    monkeypatch.setattr(
        device_crud,
        "get_device_by_id",
        AsyncMock(
            return_value=SimpleNamespace(
                id=device_id,
                name="Living Room Hub",
                type=0,
                is_revoked=False,
                is_active=True,
                is_registered=True,
                key_hint="thz_####1234",
                created_at=datetime.now(timezone.utc),
                updated_at=None,
            )
        ),
    )
    detail_res = client.get(f"/api/v1/devices/client/{device_id}", headers=headers)
    assert detail_res.status_code == 200
    assert detail_res.json()["key_hint"] == "thz_####1234"

    monkeypatch.setattr(
        device_crud, "toggle_device_state", AsyncMock(return_value=False)
    )
    toggle_res = client.patch(
        f"/api/v1/devices/client/{device_id}/status", headers=headers
    )
    assert toggle_res.status_code == 200
    assert toggle_res.json() == {"is_active": False}

    monkeypatch.setattr(
        device_crud, "rotate_device_api_key", AsyncMock(return_value=device_id)
    )
    rot_res = client.patch(
        f"/api/v1/devices/client/{device_id}/rotate-key", headers=headers
    )
    assert rot_res.status_code == 200
    assert rot_res.json()["api_key"].startswith("thz_")

    monkeypatch.setattr(device_crud, "revoke_device", AsyncMock(return_value=True))
    rev_res = client.patch(
        f"/api/v1/devices/client/{device_id}/revoke", headers=headers
    )
    assert rev_res.status_code == 200

    monkeypatch.setattr(
        device_crud, "delete_device_by_id", AsyncMock(return_value=device_id)
    )
    del_res = client.delete(f"/api/v1/devices/client/{device_id}", headers=headers)
    assert del_res.status_code == 200


def test_edge_device_verify_checks_device_id_type_rate_limit_and_ttl(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    from app.core.config import settings

    real_device_id = uuid4()
    other_device_id = uuid4()
    api_key = security.generate_api_key()

    monkeypatch.setattr(
        device_crud,
        "get_device_auth_by_api_key",
        AsyncMock(return_value=SimpleNamespace(id=real_device_id, type=0)),
    )
    update_mock = AsyncMock()
    monkeypatch.setattr(device_crud, "update_device", update_mock)

    # Mismatched device ID must return verified=False
    bad_res = client.post(
        "/api/v1/devices/edge/auth/verify",
        json={
            "id": str(other_device_id),
            "key": api_key,
            "type": 0,
            "mac_address": "00:1A:2B:3C:4D:5E",
            "firmware": "1.0.0",
            "ip_address": "192.168.1.10",
        },
    )
    assert bad_res.status_code == 200
    assert bad_res.json() == {"session_token": None, "verified": False}
    update_mock.assert_not_awaited()

    # Mismatched device type must return verified=False
    bad_type_res = client.post(
        "/api/v1/devices/edge/auth/verify",
        json={
            "id": str(real_device_id),
            "key": api_key,
            "type": 1,
            "mac_address": "00:1A:2B:3C:4D:5E",
            "firmware": "1.0.0",
            "ip_address": "192.168.1.10",
        },
    )
    assert bad_type_res.status_code == 200
    assert bad_type_res.json() == {"session_token": None, "verified": False}

    # Matching device ID and type succeeds with 256-bit token and TTL
    ok_res = client.post(
        "/api/v1/devices/edge/auth/verify",
        json={
            "id": str(real_device_id),
            "key": api_key,
            "type": 0,
            "mac_address": "00:1A:2B:3C:4D:5E",
            "firmware": "1.0.0",
            "ip_address": "192.168.1.10",
        },
    )
    assert ok_res.status_code == 200
    body = ok_res.json()
    assert body["verified"] is True
    assert len(body["session_token"]) >= 32
    assert fake_cache.store[str(real_device_id)] == body["session_token"]
    assert fake_cache.ttls[str(real_device_id)] == settings.DEVICE_SESSION_TTL
    _, update_payload, updated_id = update_mock.call_args.args
    assert updated_id == real_device_id
    assert update_payload["is_registered"] is True

    # Rate limiting kicks in after DEVICE_AUTH_MAX_ATTEMPTS
    rate_device_id = uuid4()
    monkeypatch.setattr(settings, "DEVICE_AUTH_MAX_ATTEMPTS", 1)
    first_fail = client.post(
        "/api/v1/devices/edge/auth/verify",
        json={
            "id": str(rate_device_id),
            "key": api_key,
            "type": 0,
            "mac_address": "00:1A:2B:3C:4D:5E",
            "firmware": "1.0.0",
            "ip_address": "192.168.1.10",
        },
    )
    assert first_fail.status_code == 200
    rate_limited = client.post(
        "/api/v1/devices/edge/auth/verify",
        json={
            "id": str(rate_device_id),
            "key": api_key,
            "type": 0,
            "mac_address": "00:1A:2B:3C:4D:5E",
            "firmware": "1.0.0",
            "ip_address": "192.168.1.10",
        },
    )
    assert rate_limited.status_code == 429


def test_device_revocation_rotation_toggle_delete_evict_cache(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    user_id = uuid4()
    device_id = uuid4()
    other_device_id = uuid4()
    headers = {"Authorization": f"Bearer {token_service.generate_access_token(user_id)}"}

    # Rotate key evicts session
    fake_cache.store[str(device_id)] = "tok-1"
    monkeypatch.setattr(
        device_crud, "rotate_device_api_key", AsyncMock(return_value=device_id)
    )
    assert (
        client.patch(
            f"/api/v1/devices/client/{device_id}/rotate-key", headers=headers
        ).status_code
        == 200
    )
    assert str(device_id) not in fake_cache.store

    # Toggle to inactive evicts session
    fake_cache.store[str(device_id)] = "tok-2"
    monkeypatch.setattr(
        device_crud, "toggle_device_state", AsyncMock(return_value=False)
    )
    assert (
        client.patch(
            f"/api/v1/devices/client/{device_id}/status", headers=headers
        ).status_code
        == 200
    )
    assert str(device_id) not in fake_cache.store

    # Revoke single evicts session
    fake_cache.store[str(device_id)] = "tok-3"
    monkeypatch.setattr(device_crud, "revoke_device", AsyncMock(return_value=True))
    assert (
        client.patch(
            f"/api/v1/devices/client/{device_id}/revoke", headers=headers
        ).status_code
        == 200
    )
    assert str(device_id) not in fake_cache.store

    # Revoke-all evicts all user device sessions
    fake_cache.store[str(device_id)] = "tok-4"
    fake_cache.store[str(other_device_id)] = "tok-5"
    monkeypatch.setattr(
        device_crud,
        "revoke_all_device",
        AsyncMock(return_value=[device_id, other_device_id]),
    )
    assert (
        client.patch("/api/v1/devices/client/revoke-all", headers=headers).status_code
        == 200
    )
    assert str(device_id) not in fake_cache.store
    assert str(other_device_id) not in fake_cache.store

    # Delete evicts session
    fake_cache.store[str(device_id)] = "tok-6"
    monkeypatch.setattr(
        device_crud, "delete_device_by_id", AsyncMock(return_value=device_id)
    )
    assert (
        client.delete(f"/api/v1/devices/client/{device_id}", headers=headers).status_code
        == 200
    )
    assert str(device_id) not in fake_cache.store


def test_pepper_changes_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "DEVICE_KEY_PEPPER", None)
    plain_fp = security.get_fingerprint("thz_sample")

    monkeypatch.setattr(settings, "DEVICE_KEY_PEPPER", "super-secret-pepper")
    peppered_fp = security.get_fingerprint("thz_sample")
    assert peppered_fp != plain_fp


@pytest.mark.asyncio
async def test_device_crud_mutations_commit(fake_db) -> None:
    device_id = uuid4()
    user_id = uuid4()
    fake_db.scalar = AsyncMock(return_value=device_id)

    await device_crud.revoke_device(fake_db, device_id, user_id)
    await device_crud.rotate_device_api_key(
        fake_db, {"hashed_key": b"x", "key_hint": "h"}, device_id, user_id
    )
    await device_crud.toggle_device_state(fake_db, device_id, user_id)
    await device_crud.delete_device_by_id(fake_db, device_id, user_id)

    assert fake_db.commit.await_count == 4


@pytest.mark.asyncio
async def test_update_thing_crud_handles_none_name_and_404(fake_db) -> None:
    thing_id = uuid4()
    user_id = uuid4()

    # Case 1: name is None while updating unit -> must return the row, not 404
    row = SimpleNamespace(name=None, unit="C")
    result = MagicMock()
    result.one_or_none.return_value = row
    fake_db.execute = AsyncMock(return_value=result)

    updated = await thing_crud.update_thing(fake_db, thing_id, user_id, {"unit": "C"})
    assert updated.name is None
    assert updated.unit == "C"
    fake_db.commit.assert_awaited_once()

    # Case 2: missing row -> raises HTTPException 404 (not swallowed to 500 by decorator)
    missing_result = MagicMock()
    missing_result.one_or_none.return_value = None
    fake_db.execute = AsyncMock(return_value=missing_result)

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await thing_crud.update_thing(fake_db, thing_id, user_id, {"unit": "F"})
    assert exc_info.value.status_code == 404


def test_things_endpoints_and_device_session_auth(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    device_id = uuid4()
    user_id = uuid4()
    thing_id = uuid4()
    fake_cache.store[str(device_id)] = "valid-session-token"

    monkeypatch.setattr(thing_crud, "add_thingz", AsyncMock())

    # Invalid device token must be rejected with 401
    unauth_res = client.post(
        "/api/v1/things",
        json=[
            {
                "slug": "temp",
                "hardware_address": "0",
                "data_type": 1,
                "thing_type": 0,
            }
        ],
        headers={"x-device-id": str(device_id), "x-device-token": "wrong-token"},
    )
    assert unauth_res.status_code == 401

    # Valid device token succeeds (including STRING and DICT data types)
    ok_res = client.post(
        "/api/v1/things",
        json=[
            {
                "slug": "temp",
                "hardware_address": "0",
                "data_type": 1,
                "thing_type": 0,
            },
            {
                "slug": "rfid_uid",
                "hardware_address": "0",
                "data_type": 4,
                "thing_type": 0,
            },
            {
                "slug": "gps",
                "hardware_address": "0",
                "data_type": 5,
                "thing_type": 0,
            },
        ],
        headers={
            "x-device-id": str(device_id),
            "x-device-token": "valid-session-token",
        },
    )
    assert ok_res.status_code == 200
    assert ok_res.json() == {"message": "Things registered successfully."}

    # Patch thing
    access = token_service.generate_access_token(user_id)
    monkeypatch.setattr(
        thing_crud,
        "update_thing",
        AsyncMock(return_value=SimpleNamespace(name="Living Temp", unit="C")),
    )
    patch_res = client.patch(
        f"/api/v1/things/{thing_id}",
        json={"name": "Living Temp", "unit": "C"},
        headers={"Authorization": f"Bearer {access}"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json() == {"name": "Living Temp", "unit": "C"}
