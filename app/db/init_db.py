"""Create ORM tables directly (development/bootstrap helper).

Run with: ``uv run python -m app.db.init_db``
"""

import asyncio

from sqlalchemy import text

from app.core.config import VALID_EMBEDDING_MODELS
from app.db.session import engine
from app.models import Base


async def create_tables() -> None:
    """Create all tables and pgvector indexes if they do not exist."""
    async with engine.begin() as conn:
        extension_exists = await conn.scalar(
            text(
                "SELECT 1 FROM pg_extension WHERE extname = 'vector'"
            )
        )
        if not extension_exists:
            await conn.execute(
                text("CREATE EXTENSION IF NOT EXISTS vector")
            )
        await conn.run_sync(Base.metadata.create_all)

        dimensions = sorted(
            {
                dimension
                for model_dimensions in VALID_EMBEDDING_MODELS.values()
                for dimension in model_dimensions
            }
        )
        for dimension in dimensions:
            await conn.execute(
                text(
                    f"""
                    CREATE INDEX IF NOT EXISTS
                        chunks_embedding_{dimension}_hnsw
                    ON chunks
                    USING hnsw (
                        (embedding::vector({dimension})) vector_cosine_ops
                    )
                    WHERE embedding_dimensions = {dimension}
                    """
                )
            )


async def main() -> None:
    """Create tables and release pooled connections."""
    await create_tables()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
