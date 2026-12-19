import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from api_services import kegg_service
from database.refdb import get_refdb_session, standalone_refdb_engine
from main import app
from models.kegg_models import KeggCompoundInDB, KeggPathwayEntry, KeggPathwayImage
from routers import hmdb


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REFDB_DB_USER", "refdb")
    monkeypatch.setenv("REFDB_DB_PASSWORD", "test-password")

    with TestClient(app, root_path="/refdb") as client:
        yield client


def test_import_and_api_share_database_credentials(client):
    async def import_url():
        async with standalone_refdb_engine() as engine:
            return engine.url

    assert asyncio.run(import_url()) == client.app.state.refdb_engine.url


def test_reference_routes_are_public(client):
    assert client.get("/health").status_code == 200
    schema = client.get("/openapi.json").json()
    assert not schema.get("security")
    assert not schema.get("components", {}).get("securitySchemes")
    assert all(not path["get"].get("security") for path in schema["paths"].values())


@pytest.mark.parametrize("path", ["/kegg", "/hmdb/metabolites/HMDB0000001/xml"])
def test_missing_database_schema_returns_503(client, monkeypatch, path):
    async def missing_schema():
        raise OperationalError(None, None, RuntimeError(1146, "table does not exist"))

    monkeypatch.setitem(app.dependency_overrides, get_refdb_session, missing_schema)
    response = client.get(path)
    assert response.status_code == 503
    assert response.json() == {"detail": "Reference database is not loaded"}


def test_kegg_pagination_uses_filtered_results(client):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    KeggCompoundInDB.__table__.create(engine)
    with Session(engine) as session:
        for entry_id, name in [("C00001", "Glucose"), ("C00002", "Fructose"), ("C00003", "D-Glucose")]:
            session.add(KeggCompoundInDB(id=entry_id, name=name, synonyms=name, formula="C6H12O6", comment=""))
        session.commit()

    async def get_test_session():
        with Session(engine) as session:
            class AsyncSessionAdapter:
                async def exec(self, statement):
                    return session.exec(statement)

            yield AsyncSessionAdapter()

    app.dependency_overrides[get_refdb_session] = get_test_session
    try:
        response = client.get(
            "/kegg/compounds",
            params={"q": "glucose", "offset": 1, "limit": 1},
        )
    finally:
        del app.dependency_overrides[get_refdb_session]
        engine.dispose()
    assert response.status_code == 200
    assert [entry["id"] for entry in response.json()["entries"]] == ["C00003"]
    assert response.json()["offset"] == 1
    assert response.json()["limit"] == 1


def test_file_endpoints_and_pathway_link(client, monkeypatch, tmp_path):
    xml = tmp_path / "HMDB0000001.xml"
    xml.write_bytes(b"<hmdb/>")
    png = tmp_path / "map00010.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")

    async def metabolite(_, accession):
        assert accession == "HMDB0000001"
        return xml, xml.stat()

    async def pathway_image(_, entry_id):
        return entry_id, png, png.stat()

    async def pathway(_, collection, entry_id):
        assert collection == "pathway"
        return KeggPathwayEntry(
            id=entry_id, name="Glycolysis", pathway_class="", description="",
            image=KeggPathwayImage(url="/kegg/pathways/map00010/image", width=1, height=1, bytes=8),
            compounds=[], reactions=[],
        )

    monkeypatch.setattr(hmdb, "resolve_metabolite_xml", metabolite)
    monkeypatch.setattr(kegg_service, "resolve_pathway_image", pathway_image)
    monkeypatch.setattr(kegg_service, "get_entry", pathway)
    response = client.get("/hmdb/metabolites/HMDB0000001/xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert response.content == xml.read_bytes()

    response = client.get("/kegg/pathways/map00010")
    assert response.status_code == 200
    assert response.json()["image"]["url"] == "/refdb/kegg/pathways/map00010/image"
    response = client.get(response.json()["image"]["url"])
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == png.read_bytes()
