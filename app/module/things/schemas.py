"""Thing schemas for request validation, DB representation, and API responses."""

from datetime import datetime
from enum import IntEnum
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel
# ──────────────────── Request Schemas ──────────────────── #

class DataType(IntEnum):
    INT = 0
    FLOAT = 1
    BOOL = 2
    VECTOR3 = 3
    STRING = 4
    DICT = 5

class ThingType(IntEnum):
    SENSOR = 0
    ACTUATOR = 1
    HYBRID = 2

class EdgeThingzRequest(BaseModel):
    slug: str
    hardware_address: str | None = "0"
    data_type: DataType
    thing_type: ThingType

class ThingzMeta(BaseModel):
    # Numeric & display formatting (INT / FLOAT / VECTOR3)
    unit: str | None = None          # e.g. "°C", "%", "V", "m/s²" (optional for BOOL/STRING/DICT)
    min: float | None = None         # gauge/slider lower bound
    max: float | None = None         # gauge/slider upper bound
    step: float | None = None        # slider increment for actuators (e.g. 0.5, 1)
    precision: int | None = None     # decimal places in UI (e.g. 1 or 2)

    # Alerting thresholds
    warn_min: float | None = None
    warn_max: float | None = None

    # Boolean / state labels (BOOL / ACTUATOR / HYBRID)
    true_label: str | None = None    # e.g. "ON", "Open"
    false_label: str | None = None   # e.g. "OFF", "Closed"
    invert: bool | None = None       # for active-low relays

    # Enum / multi-field hints (STRING / DICT)
    options: list[str] | None = None # preset modes e.g. ["auto", "cool", "heat"]

    # UI presentation
    icon: str | None = None          # e.g. "thermometer", "lightbulb"
    color: str | None = None         # e.g. "#27ae60"

    model_config = {"extra": "allow"}




class UpdateThingRequest(BaseModel):
    name: str | None = None
    meta: ThingzMeta | None = None


# ──────────────────── Response Schemas ──────────────────── #


class ThingResponse(BaseModel):
    """Single thing response for GET endpoints."""

    id: UUID
    device_id: UUID
    thing_type: int
    data_type: int
    name: str | None = None
    unit: str | None = None
    slug: str
    hardware_address: str | None = "0"
    is_active: bool = True
    meta: dict[str, Any] = {}
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class ThingUpdateResponse(BaseModel):
    """Returned after updating a thing's name/unit."""

    name: str | None = None
    meta: ThingzMeta | None = None

class ThingToggleResponse(BaseModel):
    """Returned after toggling a thing's active status."""

    is_active: bool


