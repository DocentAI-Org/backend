"""Storage's part of the health check (spec 027, research R8)."""

from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.integrations import storage
from app.integrations.storage import SupabaseStorage


def _storage() -> SupabaseStorage:
    settings = Settings(  # pyright: ignore[reportCallIssue]  (_env_file is not in the signature)
        _env_file=None,
        supabase_url="https://project.supabase.test",
        supabase_service_role_key="service-key",
    )
    return SupabaseStorage(settings)


def _answer(monkeypatch: pytest.MonkeyPatch, result: int | Exception) -> list[str]:
    calls: list[str] = []

    def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        calls.append(f"{method} {url}")
        if isinstance(result, Exception):
            raise result
        return httpx.Response(result, request=httpx.Request(method, url))

    monkeypatch.setattr(storage.httpx, "request", request)
    return calls


def test_storage_is_reachable_when_the_bucket_answers(monkeypatch) -> None:
    calls = _answer(monkeypatch, 200)

    assert _storage().is_reachable() is True
    assert calls == [
        "GET https://project.supabase.test/storage/v1/bucket/course-material"
    ]


@pytest.mark.parametrize("status", [400, 401, 404, 500])
def test_storage_is_unreachable_on_an_error_status(monkeypatch, status: int) -> None:
    _answer(monkeypatch, status)

    assert _storage().is_reachable() is False


def test_storage_is_unreachable_without_an_answer(monkeypatch) -> None:
    _answer(monkeypatch, httpx.ConnectError("no route"))

    assert _storage().is_reachable() is False
