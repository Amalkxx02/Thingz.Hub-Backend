from uuid import UUID

from pydantic import BaseModel, HttpUrl, field_validator

# =====================================================================
#  Request Schemas
# =====================================================================


class CreateRequest(BaseModel):
    name: str
    profile: HttpUrl | None = None


# =====================================================================
#  DTO Schemas
# =====================================================================


class UserModel(BaseModel):
    """Full DB row representation for internal use."""

    user_id: UUID
    name: str
    profile: str | None = None


# =====================================================================
#  Response Schemas
# =====================================================================


class UserResponse(BaseModel):
    """User response returned from GET and POST endpoints."""

    user_id: UUID
    name: str
    profile: HttpUrl | None = None

    @field_validator("profile", mode="before")
    @classmethod
    def _normalize_null_string_profile(cls, value):
        if value in ("", "None", "null"):
            return None
        return value

    model_config = {"from_attributes": True}
