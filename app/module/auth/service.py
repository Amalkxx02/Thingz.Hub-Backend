import html
import logging
from uuid import UUID, uuid4
from fastapi import HTTPException, status
from pydantic import EmailStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheDB
from app.core.config import settings
from app.core.mail import send_mail
from app.core import security

# cruds
from app.module.auth import crud as auth_crud
from app.module.users import crud as user_crud
from app.module.tokens import crud as token_crud

# services
from app.module.users import service as user_service
from app.module.tokens import service as token_service

# models
from app.module.auth.models import Auth
from app.module.users.models import User

# schemas
from app.module.auth.schemas import AuthModel, PasswordVerify, UserSignIn, UserSignUp, PasswordReset
from app.common.response import MessageResponse
from app.module.tokens.schemas import RefreshTokenResponse, TokenResponse

# utils
from app.module.users.schemas import UserModel
from app.utils import datetime_utils

logger = logging.getLogger(__name__)

VERIFY_TOKEN_PREFIX = "email_verify:"
RESET_TOKEN_PREFIX = "password_reset:"
RESEND_COOLDOWN_PREFIX = "email_resend_cooldown:"

# =====================================================================
# 0. READ SERVICE (ID & EMAIL)
# =====================================================================

# async def get_auth_by_id(db: AsyncSession, user_id: UUID):
#     """Get user by ID"""
#     return await auth_crud.get_auth_by_id(db, user_id)


# async def get_auth_by_email(db: AsyncSession, email: str):
#     """Get user by email"""
#     return await auth_crud.get_auth_by_email(db, email)


# =====================================================================
# 1. ONBOARD SERVICE (Sign_up -> Verify)
# =====================================================================


async def sign_up(
    db: AsyncSession, cache_db: CacheDB, user: UserSignUp
) -> MessageResponse:

    email = user.email
    auth_data: Auth = await auth_crud.get_auth_by_email(db, email)

    if auth_data:
        if auth_data.verified:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered and verified. Please login.",
            )
        last_attempt = auth_data.updated_at or auth_data.created_at
        if last_attempt and not (
            datetime_utils.add_time(last_attempt, 1)
            < datetime_utils.get_current_utc_time()
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered but not verified. Check your inbox.",
            )

    hashed_password = security.hash_password(user.password)

    auth_db_data = AuthModel(email=user.email,password=hashed_password).model_dump()

    auth_data: Auth = await auth_crud.upsert_auth(
        db, auth_db_data
    )

    user_model = UserModel(
        user_id=auth_data.id,
        name=user.name,
        profile=str(user.profile) if user.profile is not None else None,
    ).model_dump()
    
    await user_crud.create_user(db, user_model)

    await _send_verification(cache_db, email, user.name)

    return MessageResponse(message="Verification link sent to your email.")


async def resend_verification(
    db: AsyncSession, cache_db: CacheDB, email: EmailStr
) -> MessageResponse:
    auth_data: Auth = await auth_crud.get_auth_by_email(db, email)
    if not auth_data or auth_data.verified:
        return MessageResponse(
            message="If the account exists and is unverified, a verification link has been sent."
        )

    cooldown_key = f"{RESEND_COOLDOWN_PREFIX}{email}"
    if await cache_db.get(cooldown_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Please wait before requesting another verification email.",
        )

    user_data = await user_crud.get_user_by_id(db, auth_data.id)
    name = user_data.name if user_data else "User"
    await _send_verification(cache_db, email, name)
    await cache_db.set(cooldown_key, "1", expire_seconds=60)

    return MessageResponse(
        message="If the account exists and is unverified, a verification link has been sent."
    )


async def verify_for_onboard(db: AsyncSession, cache_db: CacheDB, token: UUID):
    cache_key = f"{VERIFY_TOKEN_PREFIX}{token}"
    email = await cache_db.get(cache_key)
    if isinstance(email, bytes):
        email = email.decode()
    if not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or Expired token"
        )

    await auth_crud.update_verify_by_email(db, email)

    await cache_db.delete(cache_key)

    return MessageResponse(message="Email verified. Account created.")


# =====================================================================
# 2. SESSION SERVICE (Sign_in, Sign_out)
# =====================================================================


async def sign_in(db: AsyncSession, user: UserSignIn):

    auth_user: Auth = await auth_crud.get_auth_by_email(db, user.email)
    if not auth_user or not security.verify_password(user.password, auth_user.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not auth_user.verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account not verified. Please check your email for the verification link.",
        )

    user: User = await user_crud.get_user_by_id(db, auth_user.id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Complete your profile.",
        )

    return await token_service.issue_auth_token(db, user.user_id)


async def refresh_token(db: AsyncSession, token: RefreshTokenResponse):
    await token_service.validate_refresh_token(db, token.jti)

    access_token = token_service.generate_access_token(token.sub)

    return TokenResponse(access_token=access_token)


async def sign_out(
    db: AsyncSession, token: RefreshTokenResponse, is_all: bool
) -> MessageResponse:
    if is_all:
        await token_crud.revoke_all_tokens(db, token.sub)
        return MessageResponse(message="All sessions signed out successfully.")
    else:
        await token_crud.revoke_token(db, token.jti, token.sub)
        return MessageResponse(message="Signed out successfully.")


# =====================================================================
# 3. RECOVERY SERVICE (Forgot -> Send -> Reset)
# =====================================================================


async def password_reset(db: AsyncSession, cache_db: CacheDB, email: PasswordReset):
    auth_user: Auth = await auth_crud.get_auth_by_email(db, email.email)
    if not auth_user:
        return MessageResponse(message="Email Sent.")

    user_data = await user_crud.get_user_by_id(db, auth_user.id)
    name = user_data.name if user_data else "User"
    await _send_password_reset(cache_db, email.email, name)
    return MessageResponse(message="Email Sent.")


async def verify_for_reset(
    db: AsyncSession, cache_db: CacheDB, token: UUID, user: PasswordVerify
):
    cache_key = f"{RESET_TOKEN_PREFIX}{token}"
    email = await cache_db.get(cache_key)
    if isinstance(email, bytes):
        email = email.decode()
    if not email:
        raise HTTPException(status_code=400, detail="Invalid or Expired token")

    hashed_password: bytes = security.hash_password(user.password)
    await auth_crud.update_password_by_email(db, email, hashed_password)

    auth_user = await auth_crud.get_auth_by_email(db, email)
    if auth_user:
        await token_crud.revoke_all_tokens(db, auth_user.id)

    await cache_db.delete(cache_key)

    return MessageResponse(message="Email verified. Password Updated.")


# =====================================================================
# 4. PRIVATE SERVICES
# =====================================================================


def _build_auth_email_html(
    title: str, name: str, body_text: str, button_label: str, link: str, ttl_minutes: int
) -> str:
    safe_name = html.escape(name)
    safe_title = html.escape(title)
    safe_body = html.escape(body_text)
    safe_label = html.escape(button_label)
    safe_link = html.escape(link, quote=True)
    return f"""
    <html>
        <body style="font-family: Arial, sans-serif; background-color: #f4f7f6; padding: 32px;">
            <div style="max-width: 520px; margin: auto; background: #ffffff; padding: 32px; border-radius: 12px;">
                <h2 style="color: #2c3e50; margin-top: 0;">{safe_title}</h2>
                <p style="color: #34495e;">Hi {safe_name},</p>
                <p style="color: #555555;">{safe_body}</p>
                <p style="margin: 28px 0;">
                    <a href="{safe_link}" style="background-color: #27ae60; color: #ffffff; padding: 12px 24px; text-decoration: none; border-radius: 6px; font-weight: bold;">{safe_label}</a>
                </p>
                <p style="color: #7f8c8d; font-size: 13px;">This link expires in {ttl_minutes} minutes. If the button does not work, copy this URL into your browser:</p>
                <p style="color: #7f8c8d; font-size: 12px; word-break: break-all;">{safe_link}</p>
            </div>
        </body>
    </html>
    """


async def _create_cache_and_send_email(
    cache_db: CacheDB,
    email: EmailStr,
    name: str,
    prefix: str,
    link_builder,
    subject: str,
    title: str,
    body_text: str,
    button_label: str,
) -> None:
    token = uuid4()
    cache_key = f"{prefix}{token}"
    ttl = settings.EMAIL_TOKEN_TTL
    await cache_db.set(cache_key, str(email), ttl)

    link = link_builder(token)
    html_content = _build_auth_email_html(
        title=title,
        name=name,
        body_text=body_text,
        button_label=button_label,
        link=link,
        ttl_minutes=max(1, ttl // 60),
    )

    sent = await send_mail(
        subject=subject,
        html_content=html_content,
        email=email,
        name=name,
    )
    if not sent:
        if settings.DEBUG:
            logger.warning("Email delivery failed in DEBUG mode; auth link: %s", link)
            return
        await cache_db.delete(cache_key)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to send email. Please try again later.",
        )


async def _send_verification(cache_db: CacheDB, email: EmailStr, name: str = "User"):
    base_url = settings.APP_BASE_URL.rstrip("/")
    await _create_cache_and_send_email(
        cache_db=cache_db,
        email=email,
        name=name,
        prefix=VERIFY_TOKEN_PREFIX,
        link_builder=lambda token: f"{base_url}{settings.API_V1_STR}/auths/verify?token={token}",
        subject="Verify your ThingzHub email",
        title="Verify Your Email",
        body_text="Welcome to ThingzHub! Please verify your email address to activate your account.",
        button_label="Verify Email",
    )


async def _send_password_reset(cache_db: CacheDB, email: EmailStr, name: str = "User"):
    if settings.FRONTEND_URL:
        base_reset = f"{settings.FRONTEND_URL.rstrip('/')}/reset-password"
    else:
        base_reset = f"{settings.APP_BASE_URL.rstrip('/')}{settings.API_V1_STR}/auths/reset"

    await _create_cache_and_send_email(
        cache_db=cache_db,
        email=email,
        name=name,
        prefix=RESET_TOKEN_PREFIX,
        link_builder=lambda token: f"{base_reset}?token={token}",
        subject="Reset your ThingzHub password",
        title="Password Reset Request",
        body_text="We received a request to reset your ThingzHub password. Click the button below to choose a new password.",
        button_label="Reset Password",
    )
