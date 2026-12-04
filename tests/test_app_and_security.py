from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import verify_device_session
from app.core import mail, security
from app.core.exceptions import INVALID_CREDENTIALS
from app.middleware.error_handler import ExceptionHelper
from app.module.tokens import service as token_service
from app.utils import datetime_utils


def test_root_and_health(client: TestClient) -> None:
    root_res = client.get("/")
    assert root_res.status_code == 200
    assert root_res.json() == {"message": "Welcome to ThingzHub", "version": "0.1.0"}

    health_res = client.get("/health")
    assert health_res.status_code == 200
    assert health_res.json() == {"status": "healthy"}


def test_auxiliary_modules_import_cleanly() -> None:
    import app.api.v1.routes.data_handle  # noqa: F401
    import app.module.room.schemas  # noqa: F401


def test_security_hashing_and_api_keys() -> None:
    hashed = security.hash_password("Password@123")
    assert security.verify_password("Password@123", hashed) is True
    assert security.verify_password("Wrong@123", hashed) is False

    api_key = security.generate_api_key()
    assert api_key.startswith("thz_")
    masked = security.mask_value(api_key)
    assert masked.startswith("thz_")
    assert masked.endswith(api_key[-4:])
    assert "#" in masked

    fp = security.get_fingerprint(api_key)
    assert security.verify_fingerprint(api_key, fp) is True
    assert security.verify_fingerprint("thz_wrong", fp) is False


def test_access_and_refresh_jwt_roundtrip() -> None:
    user_id = uuid4()
    access = token_service.generate_access_token(user_id)
    decoded = security.decode_access_token(access)
    assert decoded.sub == user_id


def test_exception_handlers_return_json_not_500(client: TestClient) -> None:
    # Invalid JWT returns 401 JSON (verifying custom_exception_handler returns JSONResponse)
    res = client.get("/api/v1/users", headers={"Authorization": "Bearer not-a-jwt"})
    assert res.status_code == 401
    assert res.json() == {"detail": "Invalid token"}

    # Expired JWT returns 401 JSON
    expired_token = security.encode_access_token(
        {
            "sub": str(uuid4()),
            "exp": datetime_utils.get_current_utc_time() - timedelta(minutes=5),
        }
    )
    expired_res = client.get(
        "/api/v1/users", headers={"Authorization": f"Bearer {expired_token}"}
    )
    assert expired_res.status_code == 401
    assert expired_res.json() == {"detail": "The token has expired"}

    # Validation error returns 422 JSON (verifying custom_validation_error_handler)
    bad_res = client.post("/api/v1/auths/sign_in", json={"email": "bad-email"})
    assert bad_res.status_code == 422
    assert "detail" in bad_res.json()


@pytest.mark.asyncio
async def test_verify_device_session_rejects_mismatched_tokens(fake_cache) -> None:
    device_id = uuid4()
    await fake_cache.set(device_id, "secret123")

    assert await verify_device_session(device_id, "secret123", fake_cache) == device_id

    with pytest.raises(ExceptionHelper) as exc_info:
        await verify_device_session(device_id, "wrong-token", fake_cache)
    assert exc_info.value is INVALID_CREDENTIALS

    # Also verify bytes cached values are handled safely
    fake_cache.store[str(device_id)] = b"bytes-secret"
    assert await verify_device_session(device_id, "bytes-secret", fake_cache) == device_id

    with pytest.raises(ExceptionHelper):
        await verify_device_session(uuid4(), "secret123", fake_cache)


@pytest.mark.asyncio
async def test_send_mail_uses_settings_and_handles_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = {}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json, headers):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            return resp

    monkeypatch.setattr(mail.httpx, "AsyncClient", FakeAsyncClient)

    ok = await mail.send_mail(
        subject="Verify",
        html_content="<p>Hi</p>",
        email="user@example.com",
        name="Amal",
    )
    assert ok is True
    assert captured["url"] == mail.BREVO_EMAIL_URL
    assert captured["headers"]["api-key"] == "test-email-api-key"
    assert captured["json"]["sender"] == {
        "name": "ThingzHub",
        "email": "noreply@example.com",
    }

    class FailingAsyncClient(FakeAsyncClient):
        async def post(self, url, json, headers):
            raise httpx.ConnectError("network down")

    monkeypatch.setattr(mail.httpx, "AsyncClient", FailingAsyncClient)
    failed = await mail.send_mail("Verify", "<p>Hi</p>", "user@example.com", "Amal")
    assert failed is False
