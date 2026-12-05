# Third-Party
import secrets
from uuid import UUID

from fastapi import Depends, Header, Query, WebSocket, WebSocketException, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from jose import ExpiredSignatureError, JWTError

from app.core import exceptions
from app.core import security
from app.core.cache import CacheDB, get_cache_db

oauth2_scheme = HTTPBearer()


async def get_current_token(
    token: HTTPAuthorizationCredentials = Depends(oauth2_scheme),
):
    token: str = (token.model_dump()).get("credentials")
    return token


async def get_authenticated_user_id(token: str = Depends(get_current_token)) -> UUID:
    try:
        return security.decode_access_token(token).sub

    except ExpiredSignatureError:
        raise exceptions.TOKEN_EXPIRED
    except JWTError:
        raise exceptions.INVALID_TOKEN


async def get_refresh_session(token: str = Depends(get_current_token)):
    try:
        return security.decode_refresh_token(token)

    except ExpiredSignatureError:
        raise exceptions.TOKEN_EXPIRED
    except JWTError:
        raise exceptions.INVALID_TOKEN


async def verify_device_session(
    x_device_id: UUID = Header(...),
    x_device_token: str = Header(...),
    cache: CacheDB = Depends(get_cache_db),
):
    cached_token = await cache.get(x_device_id)
    if isinstance(cached_token, bytes):
        cached_token = cached_token.decode()
    if not cached_token or not secrets.compare_digest(cached_token, x_device_token):
        raise exceptions.INVALID_CREDENTIALS

    return x_device_id


async def get_ws_authenticated_user_id(
    websocket: WebSocket,
    jwt_key: str | None = Query(default=None),
    token: str | None = Query(default=None),
) -> UUID:
    raw_token = token or jwt_key
    if not raw_token:
        auth_header = websocket.headers.get("authorization")
        if auth_header and auth_header.lower().startswith("bearer "):
            raw_token = auth_header[7:].strip()

    if not raw_token:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Missing authentication token",
        )

    try:
        return security.decode_access_token(raw_token).sub
    except ExpiredSignatureError:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="The token has expired",
        )
    except JWTError:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Invalid token",
        )


async def verify_ws_device_session(
    x_device_id: UUID | None = Header(default=None),
    x_device_token: str | None = Header(default=None),
    device_id: UUID | None = Query(default=None),
    token: str | None = Query(default=None),
    cache: CacheDB = Depends(get_cache_db),
) -> UUID:
    resolved_device_id = x_device_id or device_id
    resolved_token = x_device_token or token

    if not resolved_device_id or not resolved_token:
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Missing device credentials",
        )

    cached_token = await cache.get(resolved_device_id)
    if isinstance(cached_token, bytes):
        cached_token = cached_token.decode()
    if not cached_token or not secrets.compare_digest(cached_token, resolved_token):
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION,
            reason="Invalid device credentials",
        )

    return resolved_device_id
