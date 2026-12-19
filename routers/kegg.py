from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from api_services import kegg_service
from database.refdb import RefdbSessionDep
from models.kegg_models import KeggEntry, KeggInfo, KeggLinkResponse, KeggPage, KeggPathwayEntry

kegg_router = APIRouter(prefix="/kegg", tags=["KEGG"])

Collection = Literal["compounds", "reactions", "pathways", "brite"]
Match = Literal["formula", "exact_mass", "mol_weight", "nop"]
COLLECTIONS = {"compounds": "compound", "reactions": "reaction", "pathways": "pathway", "brite": "brite"}
CACHE_HEADERS = {"Cache-Control": "private, max-age=86400"}


@kegg_router.get("")
async def dataset_info(session: RefdbSessionDep) -> KeggInfo:
    return await kegg_service.get_info(session)


@kegg_router.get("/{collection}", response_model_exclude_none=True)
async def entries(
    collection: Collection,
    session: RefdbSessionDep,
    q: Annotated[str | None, Query(min_length=1, max_length=256)] = None,
    match: Match | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> KeggPage:
    if match is not None and q is None:
        raise HTTPException(400, "match requires q")
    return await kegg_service.page_entries(session, COLLECTIONS[collection], q, match, offset, limit)


@kegg_router.get("/{collection}/{entry_id}")
async def entry(collection: Collection, entry_id: str, session: RefdbSessionDep, request: Request) -> KeggEntry:
    result = await kegg_service.get_entry(session, COLLECTIONS[collection], entry_id)
    if isinstance(result, KeggPathwayEntry) and result.image is not None:
        result.image.url = request.url_for("pathway_image", entry_id=result.id).path
    return result


@kegg_router.get("/{collection}/{entry_id}/links/{target}")
async def links(collection: Collection, entry_id: str, target: Collection, session: RefdbSessionDep) -> KeggLinkResponse:
    return await kegg_service.link_entry(session, COLLECTIONS[collection], entry_id, COLLECTIONS[target])


@kegg_router.get(
    "/pathways/{entry_id}/image", response_class=Response, responses={200: {"content": {"image/png": {}}}}
)
async def pathway_image(entry_id: str, session: RefdbSessionDep) -> FileResponse:
    pathway_id, path, stat_result = await kegg_service.resolve_pathway_image(session, entry_id)
    return FileResponse(
        path,
        media_type="image/png",
        filename=f"{pathway_id}.png",
        stat_result=stat_result,
        content_disposition_type="inline",
        headers=CACHE_HEADERS,
    )


@kegg_router.get("/brite/{entry_id}/tree")
async def brite_tree(entry_id: str, session: RefdbSessionDep) -> JSONResponse:
    tree = await kegg_service.get_brite_tree(session, entry_id)
    return JSONResponse(tree, headers=CACHE_HEADERS)
