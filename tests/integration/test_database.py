import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from licenselens.api.main import create_app
from licenselens.config import Settings
from licenselens.db.models import Document
from licenselens.db.repository import DocumentRepository
from licenselens.db.session import make_engine, make_sessionmaker

ROWS = [
    {
        "id": "001",
        "title": "Alpha",
        "spdx_id": "MIT",
        "kind": "circular",
        "year": 2024,
        "tags": ["a", "b"],
    },
    {
        "id": "002",
        "title": "Beta",
        "spdx_id": "Apache-2.0",
        "kind": "guideline",
        "year": 2025,
        "tags": ["b"],
    },
    {"id": "003", "title": "Gamma", "kind": "circular", "year": 2025, "tags": []},
]


@pytest.fixture
def settings(database_url):
    return Settings(app_env="ci", database_url=database_url, _env_file=None)


@pytest.fixture
async def seeded(settings):
    """Fresh rows for each test: delete, insert, and hand back the settings."""
    engine = make_engine(settings)
    async with make_sessionmaker(engine)() as session, session.begin():
        await session.execute(text("DELETE FROM documents"))
        for record in ROWS:
            meta = {key: value for key, value in record.items() if key not in ("id", "title")}
            session.add(
                Document(
                    external_id=record["id"],
                    title=record["title"],
                    sha256=record["id"] * 21,
                    metadata_=meta,
                )
            )
    await engine.dispose()
    return settings


async def test_migrations_created_the_tables(settings):
    engine = make_engine(settings)
    async with engine.connect() as conn:
        tables = set(
            await conn.scalars(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
            )
        )
        version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
    await engine.dispose()
    assert {"documents", "pages", "alembic_version"} <= tables
    assert version


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"kind": "circular"}, ["001", "003"]),
        ({"year": "2025"}, ["002", "003"]),  # text in the URL, number in JSONB
        ({"tags": "b"}, ["001", "002"]),  # an item inside a list
        ({"kind": "circular", "year": "2025"}, ["003"]),
    ],
)
async def test_repository_filters(seeded, filters, expected):
    engine = make_engine(seeded)
    async with make_sessionmaker(engine)() as session:
        total, items = await DocumentRepository(session).list(
            q=None,
            filters=filters,
            limit=10,
            offset=0,
        )
    await engine.dispose()
    assert [item["id"] for item in items] == expected
    assert total == len(expected)


def test_api_against_real_database(seeded):
    with TestClient(create_app(seeded)) as client:
        assert client.get("/ready").json()["checks"]["database"] is True
        # Retrieval by external_id
        assert client.get("/v1/documents/001").json()["id"] == "001"
        assert client.get("/v1/documents/002").json()["title"] == "Beta"
        # Retrieval by spdx_id
        assert client.get("/v1/documents/MIT").json()["id"] == "001"
        assert client.get("/v1/documents/Apache-2.0").json()["id"] == "002"
        # Non-existent returns 404
        assert client.get("/v1/documents/nonexistent").status_code == 404
        assert client.get("/v1/documents", params={"q": "gamm"}).json()["total"] == 1


async def test_document_repository_get_by_external_and_spdx_id(seeded):
    engine = make_engine(seeded)
    async with make_sessionmaker(engine)() as session:
        repo = DocumentRepository(session)
        # by external_id
        doc_by_ext = await repo.get("001")
        assert doc_by_ext is not None
        assert doc_by_ext["id"] == "001"
        assert doc_by_ext["spdx_id"] == "MIT"

        # by spdx_id
        doc_by_spdx = await repo.get("MIT")
        assert doc_by_spdx is not None
        assert doc_by_spdx["id"] == "001"
        assert doc_by_spdx["title"] == "Alpha"

        # missing returns None
        assert await repo.get("nonexistent") is None
    await engine.dispose()


def test_loader_is_idempotent(database_url, tmp_path):
    data = tmp_path / "records.json"
    data.write_text(json.dumps([{"id": "L1", "x": 1}, {"id": "L2", "x": 2}]), encoding="utf-8")
    env = {**os.environ, "APP_ENV": "ci", "DATABASE_URL": database_url, "DATA_FILE": str(data)}

    def run() -> str:
        cmd = [sys.executable, "scripts/load_db.py"]
        return subprocess.run(cmd, env=env, check=True, capture_output=True, text=True).stdout

    assert "inserted=2" in run()
    assert "inserted=0 updated=0 unchanged=2" in run()
