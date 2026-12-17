"""OpenRouter's model list, prices and key check (specs/026), against a mocked HTTP
transport: no call leaves the machine."""

import uuid

import httpx
import pytest

from app.core.config import Settings
from app.llm import openrouter
from app.llm.catalog import ModelCatalog
from app.llm.credentials import CredentialAccess

BASE = "https://openrouter.ai/api/v1"
LIST = {
    "data": [
        {
            "id": "qwen/qwen-2.5-7b-instruct",
            "name": "Qwen2.5 7B Instruct",
            "pricing": {"prompt": "0.00000004", "completion": "0.0000001"},
        },
        {
            "id": "meta-llama/llama-3.3-70b-instruct:free",
            "name": "Llama 3.3 70B (free)",
            "pricing": {"prompt": "0", "completion": "0"},
        },
        {
            "id": "openrouter/auto",
            "name": "Auto Router",
            "pricing": {"prompt": "-1", "completion": "-1"},
        },
        {
            "id": "google/lyria-4",
            "name": "Lyria 4",
            "pricing": {"prompt": "0", "completion": "0", "request": "0.1"},
        },
        {"id": "odd/no-pricing", "name": "Odd"},
        {
            "id": "odd/garbled",
            "name": "Garbled",
            "pricing": {"prompt": "n/a", "completion": None},
        },
    ]
}


def http(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def by_id(models) -> dict:
    return {m.id: m for m in models}


def test_prices_are_read_per_million_tokens_and_free_models_marked() -> None:
    models = by_id(openrouter.parse_models(LIST))

    qwen = models["qwen/qwen-2.5-7b-instruct"]
    assert qwen.label == "Qwen2.5 7B Instruct"
    assert (qwen.input_price_per_mtok, qwen.output_price_per_mtok) == (0.04, 0.1)
    assert qwen.free is False
    free = models["meta-llama/llama-3.3-70b-instruct:free"]
    assert (free.input_price_per_mtok, free.output_price_per_mtok, free.free) == (
        0.0,
        0.0,
        True,
    )
    # Priced per request, not free.
    assert models["google/lyria-4"].free is False


@pytest.mark.parametrize("model", ["openrouter/auto", "odd/no-pricing", "odd/garbled"])
def test_variable_missing_or_unreadable_prices_are_unknown(model) -> None:
    info = by_id(openrouter.parse_models(LIST))[model]

    assert (info.input_price_per_mtok, info.output_price_per_mtok) == (None, None)
    assert info.free is False


def test_the_list_is_fetched_with_the_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=LIST)

    models = openrouter.fetch_models(BASE, "sk-or-test", http(handler))

    assert len(models) == len(LIST["data"])
    assert str(seen[0].url) == f"{BASE}/models"
    assert seen[0].headers["Authorization"] == "Bearer sk-or-test"


@pytest.mark.parametrize(
    ("status", "result"),
    [(200, "ok"), (401, "rejected"), (403, "rejected"), (500, "unreachable")],
)
def test_a_key_is_checked_against_openrouter(status, result) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{BASE}/key"
        return httpx.Response(status, json={"data": {}})

    assert openrouter.check_key(BASE, "sk-or-test", http(handler)) == result


def test_a_key_check_without_network_is_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    assert openrouter.check_key(BASE, "sk-or-test", http(handler)) == "unreachable"


def settings(**values) -> Settings:
    # pydantic-settings' _env_file is not in the generated signature.
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def test_the_catalogue_offers_openrouter_only_with_the_servers_key(
    monkeypatch,
) -> None:
    keys: list[str | None] = []

    def fetch(base_url, api_key, client=None):
        keys.append(api_key)
        return openrouter.parse_models(LIST)

    monkeypatch.setattr(openrouter, "fetch_models", fetch)
    monkeypatch.setattr("app.llm.catalog._ollama", lambda settings: [])

    without = ModelCatalog(settings())
    with_key = ModelCatalog(settings(openrouter_api_key="sk-or-server"))

    assert without.source("openrouter") is None
    source = with_key.source("openrouter")
    assert source is not None and source.label == "OpenRouter" and source.reachable
    assert "qwen/qwen-2.5-7b-instruct" in {m.id for m in source.models}
    assert keys == ["sk-or-server"]


def test_a_stored_openrouter_key_lists_and_checks_through_openrouter(
    monkeypatch,
) -> None:
    calls: list[tuple[str, str, str]] = []

    def fetch(base_url, api_key, client=None):
        calls.append(("models", base_url, api_key))
        return openrouter.parse_models(LIST)

    def check(base_url, api_key, client=None):
        calls.append(("key", base_url, api_key))
        return "rejected"

    monkeypatch.setattr(openrouter, "fetch_models", fetch)
    monkeypatch.setattr(openrouter, "check_key", check)
    stored = CredentialAccess(
        uuid.uuid4(), "openrouter", "Mine", None, "sk-or-own-1234"
    )
    catalog = ModelCatalog(settings())

    assert catalog.check_key(stored) == "rejected"
    source = catalog.credential_models(stored)

    assert source.provider == "openrouter" and source.reachable
    assert calls == [
        ("key", BASE, "sk-or-own-1234"),
        ("models", BASE, "sk-or-own-1234"),
    ]


# --- US3: the price table and the cost ---------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def listing(monkeypatch):
    """OpenRouter's public list, counted; `fail` makes it unreachable."""
    state = {"fetches": 0, "fail": False}

    def fetch(base_url, api_key, client=None):
        state["fetches"] += 1
        if state["fail"]:
            raise httpx.ConnectError("no route")
        return openrouter.parse_models(LIST)

    monkeypatch.setattr(openrouter, "fetch_models", fetch)
    return state


def test_the_table_keeps_known_prices_only(listing) -> None:
    table = openrouter.PriceTable(Clock())

    table.refresh(BASE)

    assert table.get("qwen/qwen-2.5-7b-instruct") == (0.04, 0.1)
    assert table.get("meta-llama/llama-3.3-70b-instruct:free") == (0.0, 0.0)
    assert table.get("openrouter/auto") is None
    assert table.get("qwen2.5:7b") is None


def test_the_table_is_fetched_again_after_an_hour(listing) -> None:
    clock = Clock()
    table = openrouter.PriceTable(clock)

    table.refresh(BASE)
    clock.now += 3599
    table.refresh(BASE)
    assert listing["fetches"] == 1

    clock.now += 2
    table.refresh(BASE)
    assert listing["fetches"] == 2


def test_a_failed_fetch_keeps_the_prices_and_waits_a_minute(listing) -> None:
    clock = Clock()
    table = openrouter.PriceTable(clock)
    table.refresh(BASE)
    listing["fail"] = True

    clock.now += 3601
    table.refresh(BASE)
    clock.now += 59
    table.refresh(BASE)

    assert listing["fetches"] == 2
    assert table.get("qwen/qwen-2.5-7b-instruct") == (0.04, 0.1)
    clock.now += 2
    table.refresh(BASE)
    assert listing["fetches"] == 3


def test_requests_arriving_during_a_fetch_do_not_fetch_again(monkeypatch) -> None:
    table = openrouter.PriceTable(Clock())
    fetches: list[str] = []

    def fetch(base_url, api_key, client=None):
        fetches.append(base_url)
        table.refresh(base_url)  # another request while this one waits
        return openrouter.parse_models(LIST)

    monkeypatch.setattr(openrouter, "fetch_models", fetch)

    table.refresh(BASE)

    assert fetches == [BASE]
    assert table.get("qwen/qwen-2.5-7b-instruct") == (0.04, 0.1)


def test_the_catalogue_fills_the_table(monkeypatch, listing) -> None:
    table = openrouter.PriceTable(Clock())
    monkeypatch.setattr(openrouter, "PRICES", table)
    stored = CredentialAccess(uuid.uuid4(), "openrouter", "Mine", None, "sk-or-1234")

    ModelCatalog(settings()).credential_models(stored)

    assert table.get("qwen/qwen-2.5-7b-instruct") == (0.04, 0.1)
    table.refresh(BASE)
    assert listing["fetches"] == 1


# --- Review: replies that are not the list -----------------------------------------

_REQUEST = httpx.Request("GET", f"{BASE}/models")
MALFORMED = {
    "html page": httpx.Response(
        200, text="<html>Just a moment…</html>", request=_REQUEST
    ),
    "no list": httpx.Response(200, json={"data": None}, request=_REQUEST),
    "a bare list": httpx.Response(200, json=[{"id": "x/y"}], request=_REQUEST),
}


@pytest.fixture(params=list(MALFORMED))
def malformed(request, monkeypatch) -> None:
    reply = MALFORMED[request.param]
    monkeypatch.setattr(openrouter, "_get", lambda *args: reply)


def test_a_reply_that_is_not_the_list_leaves_openrouter_unreachable(
    malformed,
) -> None:
    catalog = ModelCatalog(settings(openrouter_api_key="sk-or-server"))
    stored = CredentialAccess(uuid.uuid4(), "openrouter", "Mine", None, "sk-or-1234")

    source = catalog.source("openrouter")
    own = catalog.credential_models(stored)

    assert source is not None and source.reachable is False
    assert own.reachable is False


def test_a_reply_that_is_not_the_list_keeps_prices_and_waits(malformed) -> None:
    clock = Clock()
    table = openrouter.PriceTable(clock)

    table.refresh(BASE)

    assert table._next_fetch == clock.now + openrouter.PriceTable.RETRY_SECONDS


def test_entries_without_a_usable_id_are_left_out() -> None:
    payload = {"data": [{"name": "no id"}, {"id": 123}, "text", *LIST["data"][:1]]}

    assert [m.id for m in openrouter.parse_models(payload)] == [
        "qwen/qwen-2.5-7b-instruct"
    ]
