from uuid import UUID
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from app.common.schemas import PaginationParams
from app.module.devices import crud as device_crud

from app.core.cache import CacheDB
from app.core.config import settings
from app.core.ws_manager import ws_manager
from app.module.devices.schemas import (
    DeviceFilter,
    DeviceKeyRotationModel,
    DeviceListResponse,
    DeviceModel,
    DeviceRequest,
    EdgeDeviceModel,
    EdgeDeviceRequest,
    DeviceResponse,
    DeviceRegisterResponse,
    DeviceToggleResponse,
    DeviceVerifyResponse,
)
from app.common.response import MessageResponse
from app.core.security import (
    generate_api_key,
    generate_session_token,
    get_fingerprint,
    mask_value,
)


# =====================================================================
# 0. READ SERVICE
# =====================================================================
async def get_device_by_id(
    db: AsyncSession, device_id: UUID, user_id: UUID
) -> DeviceResponse:
    device = await device_crud.get_device_by_id(db, device_id, user_id)
    if not device:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device not found or unauthorized access",
        )

    return DeviceResponse.model_validate(device)


async def list_devices_by_user_id(
    db: AsyncSession, pagination: PaginationParams, filter: DeviceFilter, user_id: UUID
) -> list[DeviceListResponse]:
    filters = filter.model_dump(exclude_none=True)
    devices = await device_crud.list_devices_by_user_id(
        db, pagination, filters, user_id
    )
    return [DeviceListResponse.model_validate(d) for d in devices] if devices else []


# async def revoke_status(db: AsyncSession, device_id: UUID, user_id: UUID) -> bool:
#     device = await device_crud.get_device_by_id(db, device_id, user_id)
#     if not device:
#         raise HTTPException(
#             status_code=status.HTTP_404_NOT_FOUND,
#             detail="Devices not found or unauthorized access",
#         )
#     return device.is_revoked

# =====================================================================
# 1. CREATE SERVICE (Sign_up -> Verify)
# =====================================================================


async def create_device(
    db: AsyncSession, device: DeviceRequest, user_id: UUID
) -> DeviceRegisterResponse:
    api_key = generate_api_key()
    masked_key = mask_value(api_key)
    hashed_key = get_fingerprint(api_key)
    device_data = DeviceModel(
        user_id=user_id,
        name=device.name,
        type=device.type,
        hashed_key=hashed_key,
        key_hint=masked_key,
    ).model_dump()

    device_id = await device_crud.create_device(db, device_data)
    return DeviceRegisterResponse(device_id=device_id, api_key=api_key)


# =====================================================================
# 1. UPDATE SERVICE (Sign_up -> Verify)
# =====================================================================


async def rotate_key_by_id(
    db: AsyncSession, device_id: UUID, user_id: UUID, cache: CacheDB | None = None
) -> DeviceRegisterResponse:
    api_key = generate_api_key()
    masked_key = mask_value(api_key)
    hashed_key = get_fingerprint(api_key)

    device_data = DeviceKeyRotationModel(
        hashed_key=hashed_key, key_hint=masked_key
    ).model_dump()

    if not await device_crud.rotate_device_api_key(db, device_data, device_id, user_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device not found, or you do not have permission to rotate key of device",
        )
    if cache is not None:
        await cache.delete(device_id)
    await ws_manager.disconnect_device(device_id, code=1008, reason="API key rotated")
    return DeviceRegisterResponse(device_id=device_id, api_key=api_key)


async def revoke_key(
    db: AsyncSession,
    user_id: UUID,
    device_id: UUID | None = None,
    cache: CacheDB | None = None,
) -> MessageResponse:
    if device_id:
        result = await device_crud.revoke_device(db, device_id, user_id)
        if not result:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Device not found, or you do not have permission to revoke this device",
            )
        if cache is not None:
            await cache.delete(device_id)
        await ws_manager.disconnect_device(device_id, code=1008, reason="Device revoked")
        return MessageResponse(
            message="Device is_revoked successfully, or already is_revoked."
        )
    else:
        revoked_ids = await device_crud.revoke_all_device(db, user_id)
        for revoked_id in revoked_ids or []:
            if cache is not None:
                await cache.delete(revoked_id)
            await ws_manager.disconnect_device(
                revoked_id, code=1008, reason="Device revoked"
            )
        return MessageResponse(message="All devices is_revoked successfully.")


async def toggle_device_by_id(
    db: AsyncSession, device_id: UUID, user_id: UUID, cache: CacheDB | None = None
) -> DeviceToggleResponse:
    is_active = await device_crud.toggle_device_state(db, device_id, user_id)
    if is_active is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Device is is_revoked or Not Found. Please contact support.",
        )
    if not is_active:
        if cache is not None:
            await cache.delete(device_id)
        await ws_manager.disconnect_device(
            device_id, code=1008, reason="Device deactivated"
        )
    return DeviceToggleResponse(is_active=is_active)


# =====================================================================
# 1. PURGE SERVICE
# =====================================================================


async def delete_device_by_id(
    db: AsyncSession, device_id: UUID, user_id: UUID, cache: CacheDB | None = None
) -> MessageResponse:
    if not await device_crud.delete_device_by_id(db, device_id, user_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Devices not found or unauthorized access",
        )
    if cache is not None:
        await cache.delete(device_id)
    await ws_manager.disconnect_device(device_id, code=1008, reason="Device deleted")
    return MessageResponse(message="Device deleted successfully.")


# =====================================================================
# 1. EDGE DEVICE SERVICE
# =====================================================================
async def verify_api_key(db: AsyncSession, api_key: str):
    hashed_key = get_fingerprint(api_key)
    device_id = await device_crud.get_device_by_api_key(db, hashed_key)
    if not device_id:
        return False
    return device_id


async def verify_device(
    db: AsyncSession, cache: CacheDB, device: EdgeDeviceRequest
) -> DeviceVerifyResponse:
    rate_key = f"rate:edge_auth:{device.id}"
    attempts = await cache.incr_with_ttl(
        rate_key, settings.DEVICE_AUTH_WINDOW_SECONDS
    )
    if attempts > settings.DEVICE_AUTH_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many verification attempts. Please try again later.",
        )

    hashed_key = get_fingerprint(device.key)
    device_record = await device_crud.get_device_auth_by_api_key(db, hashed_key)

    if (
        not device_record
        or device_record.id != device.id
        or device_record.type != device.type
    ):
        return DeviceVerifyResponse(verified=False)

    await cache.delete(rate_key)
    session_token = generate_session_token()
    await cache.set(
        device_record.id, session_token, expire_seconds=settings.DEVICE_SESSION_TTL
    )

    device_data = EdgeDeviceModel(
        mac_address=device.mac_address,
        firmware=device.firmware,
        ip_address=device.ip_address,
    ).model_dump()

    await device_crud.update_device(db, device_data, device_record.id)

    return DeviceVerifyResponse(session_token=session_token, verified=True)
