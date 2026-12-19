import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel.ext.asyncio.session import AsyncSession


def refdb_name() -> str:
    return os.getenv("REFDB_DB_NAME", "kawaru_refdb")


def refdb_data_root() -> Path | None:
    value = os.getenv("REFDB_DATA_ROOT", "data").strip()
    return Path(value) if value else None


def database_url() -> URL:
    username = os.getenv("REFDB_DB_USER")
    password = os.getenv("REFDB_DB_PASSWORD")
    if not username or not password:
        raise ValueError("Set REFDB_DB_USER and REFDB_DB_PASSWORD")
    return URL.create(
        "mysql+asyncmy",
        username=username,
        password=password,
        host=os.getenv("REFDB_DB_HOST", "127.0.0.1"),
        port=int(os.getenv("REFDB_DB_PORT", "3306")),
        database=refdb_name(),
        query={"charset": "utf8mb4"},
    )


async def get_refdb_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with AsyncSession(request.app.state.refdb_engine) as session:
        yield session


RefdbSessionDep = Annotated[AsyncSession, Depends(get_refdb_session)]


@asynccontextmanager
async def standalone_refdb_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url(), poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


def is_refdb_missing_error(exc: BaseException) -> bool:
    args = getattr(getattr(exc, "orig", None), "args", ())
    return bool(args) and args[0] in {1049, 1054, 1146}
