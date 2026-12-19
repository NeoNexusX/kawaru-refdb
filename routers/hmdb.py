from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Response
from fastapi.responses import FileResponse

from api_services.hmdb_service import resolve_metabolite_xml
from database.refdb import RefdbSessionDep
from models.hmdb_models import ACCESSION_INPUT_PATTERN, normalize_accession

hmdb_router = APIRouter(prefix="/hmdb", tags=["HMDB"])


@hmdb_router.get(
    "/metabolites/{accession}/xml",
    response_class=Response,
    summary="HMDB 代谢物 XML",
    responses={
        200: {"content": {"application/xml": {}}},
        404: {"description": "条目不存在或 XML 文件缺失"},
        503: {"description": "参考库尚未就绪"},
    },
)
async def get_metabolite_xml(
    accession: Annotated[str, Path(pattern=ACCESSION_INPUT_PATTERN)],
    session: RefdbSessionDep,
) -> FileResponse:
    normalized = normalize_accession(accession)
    if normalized is None:
        raise HTTPException(404, "HMDB metabolite not found")

    path, file_stat = await resolve_metabolite_xml(session, normalized)
    return FileResponse(
        path,
        media_type="application/xml",
        filename=f"{normalized}.xml",
        stat_result=file_stat,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, max-age=86400"},
    )
