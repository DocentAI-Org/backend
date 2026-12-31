"""An unexpected exception answers with the error schema and logs no message (AGENTS.md
III and VI)."""

import logging

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client():
    app = create_app()

    @app.get("/broken")
    def broken(email: str = "", text: str = "") -> None:
        try:
            raise ValueError(email)
        except ValueError as exc:
            raise RuntimeError(text) from exc

    # raise_server_exceptions stays on: the server would log whatever reaches it.
    return TestClient(app)


def test_an_unhandled_exception_has_a_code_and_cors_headers(client) -> None:
    response = client.get("/broken", headers={"Origin": "http://localhost:3000"})

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "Unexpected error.",
            "details": None,
        }
    }
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_the_log_says_where_it_failed_without_quoting_data(client, caplog) -> None:
    with caplog.at_level(logging.ERROR):
        client.get("/broken?email=lucas@example.org&text=Soy Lucas")

    assert "RuntimeError" in caplog.text and "ValueError" in caplog.text
    assert "in broken" in caplog.text
    assert "example.org" not in caplog.text and "Lucas" not in caplog.text
