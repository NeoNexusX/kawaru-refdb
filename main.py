import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from database.refdb import database_url, is_refdb_missing_error
from routers.hmdb import hmdb_router
from routers.kegg import kegg_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine = create_async_engine(database_url(), pool_pre_ping=True)
    app.state.refdb_engine = engine
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(
    title="Kawaru RefDB", version="0.1.0", lifespan=lifespan, root_path=os.getenv("REFDB_ROOT_PATH", "")
)
app.include_router(hmdb_router)
app.include_router(kegg_router)


@app.exception_handler(DBAPIError)
async def handle_database_error(_: Request, exc: DBAPIError) -> JSONResponse:
    if not is_refdb_missing_error(exc):
        raise exc
    return JSONResponse(status_code=503, content={"detail": "Reference database is not loaded"})


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
