import pytest
import pytest_asyncio
import os
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db_session
from app.main import create_app
from app.core.config import get_settings
from app.models import Fixture, ProviderConfig, ProviderType


@pytest_asyncio.fixture(scope="session")
async def test_engine():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
async def clean_tables(test_engine):
    """Clean all tables before each test."""
    async with test_engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(table.delete())
    yield


@pytest_asyncio.fixture
async def test_session(test_engine):
    async_session = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        yield session
        await session.rollback()


@pytest_asyncio.fixture
async def sample_fixture(test_session):
    """Create a fixture for use in tests."""
    fixture = Fixture(
        name="Test Fixture",
        description="A test fixture",
        content={
            "metadata": {"name": "test", "version": "1.0"},
            "tests": [{"id": "t1", "prompt": "Test prompt", "expected": "Test response"}],
        },
        schema_version="1.0",
    )
    test_session.add(fixture)
    await test_session.commit()
    await test_session.refresh(fixture)
    return fixture


@pytest_asyncio.fixture
async def sample_provider(test_session):
    provider = ProviderConfig(
        name="Mock Provider",
        provider_type=ProviderType.MOCK,
        model="mock-model",
        is_active=True,
    )
    test_session.add(provider)
    await test_session.commit()
    await test_session.refresh(provider)
    return provider


@pytest_asyncio.fixture
async def client(test_engine, sample_fixture, sample_provider):
    os.environ["ENVIRONMENT"] = "test"
    os.environ["SYNC_AUDIT_EXECUTION"] = "true"

    from app.core.config import get_settings
    get_settings.cache_clear()

    app = create_app()

    async_session = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with async_session() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    app.dependency_overrides.clear()
    get_settings.cache_clear()


class TestFixtureCRUD:
    """CRUD operations for fixtures via the API."""

    async def test_create_fixture_valid(self, client, test_session, sample_fixture):
        """Test creating a fixture with valid content including metadata and tests keys."""
        fixture_data = {
            "name": "test-fixture",
            "description": "A test fixture",
            "content": {
                "metadata": {"name": "test", "version": "1.0"},
                "tests": [{"id": "t1", "prompt": "p", "expected": "e"}],
            },
            "schema_version": "1.0",
        }
        resp = await client.post("/api/v1/fixtures", json=fixture_data)
        assert resp.status_code == 201, f"Expected 201, got {resp.status_code}: {resp.text}"
        created = resp.json()
        assert created["name"] == "test-fixture"
        assert created["version"] == 1
        assert created["description"] == "A test fixture"
        assert "id" in created

    async def test_create_fixture_missing_keys(self, client, test_session):
        """Test creating a fixture fails when content missing required keys."""
        fixture_data = {
            "name": "bad-fixture",
            "description": "Missing keys",
            "content": {"other_key": "value"},  # missing metadata and tests
            "schema_version": "1.0",
        }
        resp = await client.post("/api/v1/fixtures", json=fixture_data)
        assert resp.status_code == 400, f"Expected 400, got {resp.status_code}"

    async def test_create_fixture_yaml_content(self, client, test_session):
        """Test creating a fixture with YAML content string."""
        import yaml
        yaml_content = yaml.dump(
            {"metadata": {"name": "test", "version": "1.0"}, "tests": [{"id": "t1", "prompt": "p", "expected": "e"}]}
        )
        fixture_data = {
            "name": "yaml-fixture",
            "description": "YAML test",
            "content": yaml_content,
            "schema_version": "1.0",
        }
        resp = await client.post("/api/v1/fixtures", json=fixture_data)
        assert resp.status_code == 201, f"Expected 201, got {resp.status_code}: {resp.text}"
        created = resp.json()
        assert created["name"] == "yaml-fixture"
        assert created["version"] == 1

    async def test_list_fixtures(self, client, test_session):
        """Test listing fixtures returns created fixtures."""
        resp = await client.get("/api/v1/fixtures")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data["total"] >= 1

    async def test_get_fixture(self, client, test_session, sample_fixture):
        """Test getting a fixture by ID."""
        resp = await client.get(f"/api/v1/fixtures/{sample_fixture.id}")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        fixture = resp.json()
        assert fixture["name"] == sample_fixture.name

    async def test_get_fixture_not_found(self, client, test_session):
        """Test getting a non-existent fixture returns 404."""
        resp = await client.get("/api/v1/fixtures/nonexistent-id")
        assert resp.status_code == 404, f"Expected 404, got {resp.status_code}"

    async def test_update_fixture(self, client, test_session, sample_fixture):
        """Test updating a fixture."""
        update_data = {
            "name": "updated-fixture",
            "description": "Updated description",
            "content": {
                "metadata": {"name": "updated", "version": "1.1"},
                "tests": [{"id": "t1", "prompt": "p", "expected": "e"}],
            },
            "schema_version": "1.1",
        }
        resp = await client.patch(f"/api/v1/fixtures/{sample_fixture.id}", json=update_data)
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        updated = resp.json()
        assert updated["name"] == "updated-fixture"
        assert updated["description"] == "Updated description"
        assert updated["version"] == sample_fixture.version + 1

    async def test_delete_fixture(self, client, test_session, sample_fixture):
        """Test deleting a fixture."""
        resp = await client.delete(f"/api/v1/fixtures/{sample_fixture.id}")
        assert resp.status_code == 204, f"Expected 204, got {resp.status_code}: {resp.text}"

        # Verify it's gone
        resp = await client.get(f"/api/v1/fixtures/{sample_fixture.id}")
        assert resp.status_code == 404

    async def test_delete_fixture_not_found(self, client, test_session):
        """Test deleting a non-existent fixture returns 404."""
        resp = await client.delete("/api/v1/fixtures/nonexistent-id")
        assert resp.status_code == 404

    async def test_export_fixture(self, client, test_session, sample_fixture):
        """Test exporting a fixture."""
        resp = await client.get(f"/api/v1/fixtures/{sample_fixture.id}/export")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        exported = resp.json()
        assert exported["name"] == sample_fixture.name

    async def test_import_fixture(self, client, test_session, sample_fixture):
        """Test importing/updating a fixture."""
        import_data = {
            "name": "imported-fixture",
            "content": {
                "metadata": {"name": "imported", "version": "2.0"},
                "tests": [{"id": "t1", "prompt": "new prompt", "expected": "new expected"}],
            },
            "schema_version": "2.0",
        }
        resp = await client.post(f"/api/v1/fixtures/{sample_fixture.id}/import", json=import_data)
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        updated = resp.json()
        assert updated["name"] == "imported-fixture"
        assert updated["version"] == sample_fixture.version + 1

    async def test_import_fixture_missing_keys(self, client, test_session, sample_fixture):
        """Test importing a fixture with content missing required keys."""
        import_data = {
            "name": "bad-import",
            "content": {"wrong_key": "value"},
            "schema_version": "1.0",
        }
        resp = await client.post(f"/api/v1/fixtures/{sample_fixture.id}/import", json=import_data)
        assert resp.status_code == 400, f"Expected 400, got {resp.status_code}"

    async def test_create_fixture_yaml_list_content(self, client, test_session):
        """Test creating a fixture with YAML content that parses to a list fails."""
        import yaml
        yaml_content = yaml.dump(["item1", "item2"])
        fixture_data = {
            "name": "yaml-list-fixture",
            "description": "YAML list test",
            "content": yaml_content,
            "schema_version": "1.0",
        }
        resp = await client.post("/api/v1/fixtures", json=fixture_data)
        assert resp.status_code == 400, f"Expected 400, got {resp.status_code}: {resp.text}"
