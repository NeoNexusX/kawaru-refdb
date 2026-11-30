import os
from logging import getLogger
from pathlib import Path

from fastapi import HTTPException
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from api_services.refdb_file_service import build_data_file_path, stat_data_file
from database.refdb import refdb_data_root
from models.hmdb_models import HmdbMetaboliteInDB, HmdbReleaseInDB

logger = getLogger(__name__)


async def resolve_metabolite_xml(session: AsyncSession, accession: str) -> tuple[Path, os.stat_result]:
    root = refdb_data_root()
    if root is None:
        raise HTTPException(503, "Reference data root is not configured")

    # A single statement reads the release and its file index together.
    result = await session.exec(
        select(HmdbReleaseInDB.version, HmdbMetaboliteInDB.rel_path)
        .select_from(HmdbReleaseInDB)
        .outerjoin(HmdbMetaboliteInDB, col(HmdbMetaboliteInDB.accession) == accession)
        .order_by(col(HmdbReleaseInDB.imported_at).desc())
        .limit(1)
    )
    row = result.first()
    if row is None:
        raise HTTPException(503, "HMDB index is not loaded")

    version, rel_path = row
    if rel_path is None:
        raise HTTPException(404, "HMDB metabolite not found")

    try:
        path = build_data_file_path(root, "hmdb", version, rel_path, f"{accession}.xml")
    except ValueError as exc:
        logger.error("hmdb xml path rejected accession=%s: %s", accession, exc)
        raise HTTPException(500, "Invalid reference file path") from exc

    return path, await stat_data_file(path, "HMDB XML file missing")
