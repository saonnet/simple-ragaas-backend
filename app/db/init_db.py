"""Create ORM tables directly (development/bootstrap helper).

Run with: ``uv run python -m app.db.init_db``
"""

import asyncio

from app.db.session import engine
from app.models import Base


async def create_tables() -> None:
    """Create all tables defined in the ORM metadata if they do not exist."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def main() -> None:
    """Create tables and release pooled connections."""
    await create_tables()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
