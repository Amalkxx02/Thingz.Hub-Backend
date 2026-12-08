from fastapi import HTTPException, status

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import StatementError
from app.module.things.models import Thing
from app.module.devices.models import Device
from uuid import UUID

from app.utils.decorators import handle_db_errors


@handle_db_errors
async def add_thingz(db: AsyncSession, payload: list):
    stmt = (
        insert(Thing)
        .values(payload)
        .on_conflict_do_nothing(
            index_elements=["device_id", "hardware_address", "slug"]
        )
    )

    await db.execute(stmt)
    await db.commit()


@handle_db_errors
async def device_thingz(db: AsyncSession, device_id: UUID, user_id: UUID):
    result = await db.execute(
        select(Thing)
        .join(Device, Thing.device_id == Device.id)
        .where(Thing.device_id == device_id, Device.user_id == user_id)
    )
    return result.scalars().all()


@handle_db_errors
async def user_thingz(db: AsyncSession, user_id: UUID):
    result = await db.execute(
        select(Thing).where(
            Thing.device_id.in_(select(Device.id).where(Device.user_id == user_id))
        )
    )
    return result.scalars().all()


@handle_db_errors
async def update_thing(db: AsyncSession, thing_id: UUID, user_id: UUID, payload: dict):
    if not payload:
        result = await db.execute(
            select(Thing.name, Thing.meta).where(
                Thing.id == thing_id,
                Thing.device_id.in_(select(Device.id).where(Device.user_id == user_id)),
            )
        )
        row = result.one_or_none()
        if not row:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No thing found to update")
        return row

    # Merge incoming meta keys into the existing JSONB instead of overwriting it
    if "meta" in payload:
        payload["meta"] = func.coalesce(Thing.meta, cast({}, JSONB)).op("||")(
            cast(payload["meta"], JSONB)
        )

    stmt = (
        update(Thing)
        .where(
            Thing.id == thing_id,
            Thing.device_id.in_(select(Device.id).where(Device.user_id == user_id)),
        )
        .values(**payload)
        .returning(Thing.name, Thing.meta)
    )
    try:
        result = await db.execute(stmt)
        row = result.one_or_none()
        if not row:
            await db.rollback()
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No thing found to update")
        await db.commit()
        return row
    except StatementError as e:
        await db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid input: {str(e)}")


@handle_db_errors
async def toggle_active(db: AsyncSession, thing_id: UUID, user_id: UUID):
    stmt = (
        update(Thing)
        .where(
            Thing.id == thing_id,
            Thing.device_id.in_(select(Device.id).where(Device.user_id == user_id)),
        )
        .values(is_active=~Thing.is_active)
        .returning(Thing.is_active)
    )

    result = await db.execute(stmt)
    await db.commit()
    return result.scalar_one()


@handle_db_errors
async def get_things_by_device_id_raw(db: AsyncSession, device_id: UUID):
    result = await db.execute(select(Thing).where(Thing.device_id == device_id))
    return result.scalars().all()


@handle_db_errors
async def get_thing_with_device(db: AsyncSession, thing_id: UUID, user_id: UUID):
    result = await db.execute(
        select(Thing, Device)
        .join(Device, Thing.device_id == Device.id)
        .where(Thing.id == thing_id, Device.user_id == user_id)
    )
    return result.first()


@handle_db_errors
async def delete_by_id(db: AsyncSession, thing_id: UUID, user_id: UUID):
    stmt = delete(Thing).where(
        Thing.id == thing_id,
        Thing.device_id.in_(select(Device.id).where(Device.user_id == user_id))
    ).returning(Thing.id)

    result = await db.execute(stmt)
    await db.commit()
    return result.scalar_one_or_none()
