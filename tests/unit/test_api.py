from unittest.mock import AsyncMock, MagicMock

import pytest

from licenselens.db.repository import DocumentRepository


def test_health_endpoint(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["version"] == "dev"


def test_git_sha_comes_from_the_environment(monkeypatch):
    from licenselens.config import Settings

    monkeypatch.setenv("GIT_SHA", "3f2c1ab")

    settings = Settings(
        app_env="ci",
        database_url="postgresql://localhost/db",
        _env_file=None,
    )

    assert settings.git_sha == "3f2c1ab"


def test_ready_endpoint(client):
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_ready_database_down(client, monkeypatch):
    from licenselens.api.deps import check_db

    async def database_down():
        return False

    client.app.dependency_overrides[check_db] = database_down

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"


def test_list_documents(client):
    response = client.get("/v1/documents?limit=2")

    assert response.status_code == 200
    data = response.json()

    assert data["total"] == 2
    assert len(data["items"]) == 2


def test_list_documents_pagination(client):
    response = client.get("/v1/documents?limit=1&offset=1")

    assert response.status_code == 200
    data = response.json()

    assert data["total"] == 2
    assert len(data["items"]) == 1
    assert data["items"][0]["id"] == "002"


def test_search_documents(client):
    response = client.get("/v1/documents?q=MIT")

    assert response.status_code == 200
    data = response.json()

    assert data["total"] == 1
    assert data["items"][0]["spdx_id"] == "MIT"


def test_metadata_filter(client):
    response = client.get("/v1/documents?spdx_id=MIT")

    assert response.status_code == 200
    data = response.json()

    assert data["total"] == 1
    assert data["items"][0]["spdx_id"] == "MIT"


def test_invalid_filter_name(client):
    response = client.get("/v1/documents?Bad-Name=1")

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")


def test_get_document_found(client):
    response = client.get("/v1/documents/001")

    assert response.status_code == 200
    assert response.json()["id"] == "001"
    assert response.json()["spdx_id"] == "MIT"


def test_get_document_by_spdx_id(client):
    response = client.get("/v1/documents/MIT")

    assert response.status_code == 200
    assert response.json()["id"] == "001"
    assert response.json()["spdx_id"] == "MIT"

    # Also test second record
    response_apache = client.get("/v1/documents/Apache-2.0")
    assert response_apache.status_code == 200
    assert response_apache.json()["id"] == "002"
    assert response_apache.json()["spdx_id"] == "Apache-2.0"


def test_missing_document(client):
    response = client.get("/v1/documents/999")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.asyncio
async def test_document_repository_get_matches_external_id_first():
    session = AsyncMock()
    mock_doc = MagicMock()
    mock_doc.external_id = "001"
    mock_doc.metadata_ = {"spdx_id": "MIT"}
    mock_doc.title = "MIT"
    mock_doc.doc_type = "record"
    mock_doc.source_url = None
    mock_doc.licence = None
    mock_doc.published_on = None
    session.scalar.return_value = mock_doc

    repo = DocumentRepository(session)
    result = await repo.get("001")

    assert result is not None
    assert result["id"] == "001"
    assert result["spdx_id"] == "MIT"
    assert session.scalar.call_count == 1


@pytest.mark.asyncio
async def test_document_repository_get_fallback_to_spdx_id():
    session = AsyncMock()
    mock_doc = MagicMock()
    mock_doc.external_id = "001"
    mock_doc.metadata_ = {"spdx_id": "MIT"}
    mock_doc.title = "MIT"
    mock_doc.doc_type = "record"
    mock_doc.source_url = None
    mock_doc.licence = None
    mock_doc.published_on = None
    # First query on external_id returns None; second query on spdx_id returns mock_doc
    session.scalar.side_effect = [None, mock_doc]

    repo = DocumentRepository(session)
    result = await repo.get("MIT")

    assert result is not None
    assert result["id"] == "001"
    assert result["spdx_id"] == "MIT"
    assert session.scalar.call_count == 2


@pytest.mark.asyncio
async def test_document_repository_get_missing_returns_none():
    session = AsyncMock()
    session.scalar.side_effect = [None, None]

    repo = DocumentRepository(session)
    result = await repo.get("nonexistent")

    assert result is None
    assert session.scalar.call_count == 2


def test_invalid_limit(client):
    response = client.get("/v1/documents?limit=0")

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")


def test_request_id_echoed(client):
    request_id = "test-request-123"

    response = client.get(
        "/health",
        headers={"X-Request-ID": request_id},
    )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == request_id


def test_generated_request_id(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.headers["X-Request-ID"]


def test_settings_required():
    from pydantic import ValidationError

    from licenselens.config import Settings

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_database_url_conversion():
    from licenselens.config import Settings

    settings = Settings(
        app_env="ci",
        database_url="postgresql://localhost:5432/testdb",
        _env_file=None,
    )

    assert settings.database_url.startswith("postgresql+asyncpg://")


def test_database_url_removes_unsupported_parameters():
    from licenselens.config import Settings

    settings = Settings(
        app_env="ci",
        database_url=("postgresql://localhost:5432/testdb?sslmode=require&channel_binding=require"),
        _env_file=None,
    )

    assert settings.database_url.startswith("postgresql+asyncpg://")
    assert "sslmode" not in settings.database_url
    assert "channel_binding" not in settings.database_url
