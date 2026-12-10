"""Create an admin token and a demo API key.

Uses ADMIN_TOKEN / DEMO_API_KEY from the environment when they are set (so the
values in .env keep working after a restart), otherwise generates new ones and
prints them. Safe to run more than once.

    python -m scripts.seed
"""

import asyncio

from sqlalchemy import select

from app.auth import display_prefix, generate_key, hash_key
from app.config import get_settings
from app.db import make_engine, make_sessionmaker
from app.models import ApiKey


async def ensure_key(session, *, name: str, plain: str | None, admin: bool) -> tuple[str | None, bool]:
    """Returns (plain key or None if it already existed, created?)."""
    if plain:
        existing = (
            await session.execute(select(ApiKey).where(ApiKey.key_hash == hash_key(plain)))
        ).scalar_one_or_none()
        if existing:
            return plain, False
    else:
        existing = (
            await session.execute(
                select(ApiKey).where(
                    ApiKey.name == name, ApiKey.is_admin.is_(admin), ApiKey.revoked_at.is_(None)
                )
            )
        ).scalar_one_or_none()
        if existing:
            return None, False
        plain = generate_key(admin=admin)

    session.add(ApiKey(name=name, key_hash=hash_key(plain), key_prefix=display_prefix(plain), is_admin=admin))
    return plain, True


async def main() -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    async with make_sessionmaker(engine)() as session:
        admin, admin_new = await ensure_key(
            session, name="admin", plain=settings.admin_token or None, admin=True
        )
        demo, demo_new = await ensure_key(
            session, name="demo", plain=settings.demo_api_key or None, admin=False
        )
        await session.commit()
    await engine.dispose()

    def line(label, value, new):
        if value is None:
            return f"{label}: already exists (created earlier, the plain value was shown then)"
        return f"{label}: {value}" + ("" if new else "  (already existed)")

    print(line("Admin token ", admin, admin_new))
    print(line("Demo API key", demo, demo_new))


if __name__ == "__main__":
    asyncio.run(main())
