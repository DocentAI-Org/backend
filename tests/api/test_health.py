from pathlib import Path

import pytest

from app.core import config
from app.core.config import Settings
from app.routers import health


def test_health_reports_service_database_and_llm(client, llm) -> None:
    response = client.get("/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "DocentAI API"
    assert body["database"] == "ok"
    assert body["llm"] == "ok"


def test_health_reports_unreachable_llm_as_degraded(client, llm) -> None:
    llm.reachable = False

    body = client.get("/v1/health").json()

    assert body["llm"] == "error"
    assert body["status"] == "degraded"


def test_old_unversioned_endpoints_are_gone(client) -> None:
    assert client.get("/health").status_code == 404
    assert client.post("/chat", json={"message": "hola"}).status_code == 404


# Spec 027: which deployment answers, and whether Storage does.


@pytest.fixture
def deployed(monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings = Settings(  # pyright: ignore[reportCallIssue]  (_env_file is not in the signature)
        _env_file=None,
        environment="staging",
        git_commit="3f9c2e1a",
        log_pseudonym_secret="log-key",
        study_export_secret="export-key",
        supabase_service_role_key="service-role-secret",
    )
    monkeypatch.setattr(health, "get_settings", lambda: settings)
    return settings


def test_health_reports_the_environment_and_commit(client, llm, deployed) -> None:
    body = client.get("/v1/health").json()

    assert body["environment"] == "staging"
    assert body["commit"] == "3f9c2e1a"
    assert body["storage"] == "ok"
    assert body["status"] == "ok"


def test_health_reports_an_unknown_commit_as_null(
    client, llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]  (_env_file is not in the signature)
    monkeypatch.setattr(config, "BUILD_COMMIT_FILE", Path("/nonexistent/BUILD_COMMIT"))
    monkeypatch.setattr(health, "get_settings", lambda: settings)

    body = client.get("/v1/health").json()

    assert body["commit"] is None
    assert body["environment"] == "development"
    assert body["status"] == "ok"


def test_health_reports_unreachable_storage_as_degraded(client, llm, storage) -> None:
    storage.reachable = False

    body = client.get("/v1/health").json()

    assert body["storage"] == "error"
    assert body["database"] == "ok"
    assert body["status"] == "degraded"


def test_health_reveals_no_secret_or_address(client, llm, storage, deployed) -> None:
    storage.reachable = False

    text = client.get("/v1/health").text

    assert "service-role-secret" not in text
    assert "log-key" not in text
    assert deployed.supabase_url not in text
    assert "postgresql" not in text
