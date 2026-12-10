import hashlib
import secrets
from datetime import timedelta

from fastapi import Depends, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import GatewayError
from app.models import ApiKey, utcnow

KEY_PREFIX = "gw-"
ADMIN_PREFIX = "gwadm-"
# don't write last_used_at on every single request
LAST_USED_RESOLUTION = timedelta(seconds=30)


def hash_key(plain: str) -> str:
    # keys are 32 random bytes, so a fast hash is fine here (no dictionary attack possible)
    # and it lets us look the key up with a single indexed query
    return hashlib.sha256(plain.encode()).hexdigest()


def generate_key(admin: bool = False) -> str:
    return (ADMIN_PREFIX if admin else KEY_PREFIX) + secrets.token_urlsafe(32)


def display_prefix(plain: str) -> str:
    return plain[:12]


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise GatewayError(
            401,
            "Missing API key. Send it as 'Authorization: Bearer <key>'.",
            code="missing_api_key",
        )
    return token.strip()


async def _lookup(session: AsyncSession, token: str) -> ApiKey | None:
    result = await session.execute(
        select(ApiKey).where(ApiKey.key_hash == hash_key(token), ApiKey.revoked_at.is_(None))
    )
    return result.scalar_one_or_none()


async def require_api_key(
    request: Request, session: AsyncSession = Depends(get_session)
) -> ApiKey:
    token = _bearer_token(request)
    key = await _lookup(session, token)
    if key is None or key.is_admin:
        raise GatewayError(401, "Incorrect API key provided.", code="invalid_api_key")

    now = utcnow()
    last = key.last_used_at
    if last is not None and last.tzinfo is None:  # sqlite drops the timezone
        last = last.replace(tzinfo=now.tzinfo)
    if last is None or now - last > LAST_USED_RESOLUTION:
        await session.execute(update(ApiKey).where(ApiKey.id == key.id).values(last_used_at=now))
        await session.commit()
        key.last_used_at = now
    return key


async def require_admin(request: Request, session: AsyncSession = Depends(get_session)) -> ApiKey:
    token = _bearer_token(request)
    key = await _lookup(session, token)
    if key is None or not key.is_admin:
        raise GatewayError(401, "Invalid admin token.", code="invalid_admin_token")
    return key
