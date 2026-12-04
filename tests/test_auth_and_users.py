from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core import security
from app.module.auth import crud as auth_crud
from app.module.auth import services as auth_services
from app.module.tokens import crud as token_crud
from app.module.tokens import service as token_service
from app.module.users import crud as user_crud
from app.utils import datetime_utils


def test_sign_up_and_verify_flow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    user_id = uuid4()
    created_auth = SimpleNamespace(
        id=user_id,
        email="alice@example.com",
        verified=False,
        created_at=datetime_utils.get_current_utc_time() - timedelta(minutes=5),
        updated_at=None,
    )

    monkeypatch.setattr(auth_crud, "get_auth_by_email", AsyncMock(return_value=None))
    monkeypatch.setattr(auth_crud, "upsert_auth", AsyncMock(return_value=created_auth))
    monkeypatch.setattr(user_crud, "create_user", AsyncMock(return_value=None))
    verify_mock = AsyncMock()
    monkeypatch.setattr(auth_crud, "update_verify_by_email", verify_mock)

    res = client.post(
        "/api/v1/auths/sign_up",
        json={
            "email": "Alice@Example.com",
            "password": "Password@123",
            "name": "Alice",
            "profile": "https://example.com/avatar.png",
        },
    )
    assert res.status_code == 201
    assert res.json() == {"message": "Verification link sent to your email."}
    assert len(fake_cache.store) == 1

    token_str, cached_email = next(iter(fake_cache.store.items()))
    assert cached_email == "alice@example.com"

    verify_res = client.get(f"/api/v1/auths/verify?token={token_str}")
    assert verify_res.status_code == 200
    assert "Verification Successful!" in verify_res.text
    verify_mock.assert_awaited_once()
    assert token_str not in fake_cache.store


def test_re_signup_after_cooldown_handles_null_updated_at_and_blocks_within_cooldown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recent_unverified = SimpleNamespace(
        id=uuid4(),
        email="bob@example.com",
        verified=False,
        created_at=datetime_utils.get_current_utc_time(),
        updated_at=None,
    )
    monkeypatch.setattr(
        auth_crud, "get_auth_by_email", AsyncMock(return_value=recent_unverified)
    )

    res = client.post(
        "/api/v1/auths/sign_up",
        json={
            "email": "bob@example.com",
            "password": "Password@123",
            "name": "Bob",
            "profile": "https://example.com/bob.png",
        },
    )
    assert res.status_code == 400
    assert "not verified" in res.json()["detail"]


def test_sign_in_refresh_and_sign_out(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = uuid4()
    hashed = security.hash_password("Password@123")

    monkeypatch.setattr(
        auth_crud,
        "get_auth_by_email",
        AsyncMock(
            return_value=SimpleNamespace(
                id=user_id,
                email="alice@example.com",
                password=hashed,
                verified=True,
            )
        ),
    )
    monkeypatch.setattr(
        user_crud,
        "get_user_by_id",
        AsyncMock(
            return_value=SimpleNamespace(
                user_id=user_id,
                name="Alice",
                profile="https://example.com/avatar.png",
            )
        ),
    )
    monkeypatch.setattr(token_crud, "create_token", AsyncMock(return_value=None))

    sign_in_res = client.post(
        "/api/v1/auths/sign_in",
        json={"email": "alice@example.com", "password": "Password@123"},
    )
    assert sign_in_res.status_code == 200
    tokens = sign_in_res.json()
    assert tokens["access_token"]
    assert tokens["refresh_token"]

    # Refresh token endpoint (verifies async await + TokenResponse keyword fix)
    monkeypatch.setattr(
        token_crud,
        "get_token_by_jti",
        AsyncMock(return_value=SimpleNamespace(is_revoked=False)),
    )
    refresh_res = client.get(
        "/api/v1/auths/refresh",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    assert refresh_res.status_code == 200
    assert refresh_res.json()["access_token"]
    assert refresh_res.json()["refresh_token"] is None

    # Revoked refresh token should fail with 401
    monkeypatch.setattr(
        token_crud,
        "get_token_by_jti",
        AsyncMock(return_value=SimpleNamespace(is_revoked=True)),
    )
    revoked_res = client.get(
        "/api/v1/auths/refresh",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    assert revoked_res.status_code == 401

    # Sign out single and all
    revoke_one = AsyncMock()
    revoke_all = AsyncMock()
    monkeypatch.setattr(token_crud, "revoke_token", revoke_one)
    monkeypatch.setattr(token_crud, "revoke_all_tokens", revoke_all)

    out_one = client.post(
        "/api/v1/auths/sign_out?is_all=false",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    assert out_one.status_code == 200
    revoke_one.assert_awaited_once()

    out_all = client.post(
        "/api/v1/auths/sign_out?is_all=true",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    assert out_all.status_code == 200
    revoke_all.assert_awaited_once()


def test_password_reset_patch_returns_json_message(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fake_cache
) -> None:
    token = uuid4()
    awaitable_update = AsyncMock()
    monkeypatch.setattr(auth_crud, "update_password_by_email", awaitable_update)
    fake_cache.store[str(token)] = "alice@example.com"

    res = client.patch(
        f"/api/v1/auths/reset?token={token}",
        json={"password": "NewPassword@123"},
    )
    assert res.status_code == 200
    assert res.json() == {"message": "Email verified. Password Updated."}
    awaitable_update.assert_awaited_once()
    assert str(token) not in fake_cache.store


def test_get_user_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    user_id = uuid4()
    access = token_service.generate_access_token(user_id)

    monkeypatch.setattr(
        user_crud,
        "get_user_by_id",
        AsyncMock(
            return_value=SimpleNamespace(
                user_id=user_id,
                name="Alice",
                profile="https://example.com/a.png",
            )
        ),
    )
    res = client.get("/api/v1/users", headers={"Authorization": f"Bearer {access}"})
    assert res.status_code == 200
    body = res.json()
    assert body["user_id"] == str(user_id)
    assert body["name"] == "Alice"

    monkeypatch.setattr(user_crud, "get_user_by_id", AsyncMock(return_value=None))
    missing_res = client.get(
        "/api/v1/users", headers={"Authorization": f"Bearer {access}"}
    )
    assert missing_res.status_code == 403
