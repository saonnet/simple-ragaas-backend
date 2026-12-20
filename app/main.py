"""FastAPI application factory and composition root."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.core.config import settings
from app.controllers.router import api_router, root_router
from app.db.session import dispose_db
from app.workers import ingest_worker


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Start the SQS ingestion worker with the app and stop it on shutdown."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    worker_task = asyncio.create_task(
        ingest_worker.run_worker(),
        name="ingest-worker",
    )
    try:
        yield
    finally:
        worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await worker_task
        await dispose_db()


def create_app() -> FastAPI:
    application = FastAPI(
        title=settings.app_name,
        version=settings.version,
        debug=settings.debug,
        lifespan=lifespan,
    )
    application.include_router(root_router)
    application.include_router(api_router)
    return application


app = create_app()
