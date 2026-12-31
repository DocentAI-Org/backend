"""Calls made with a stored key (specs/019): the replies a key check must not take for a
model list, and the addresses a deployed server must not call."""

import socket
import uuid

import httpx
import httpx2
import pytest

from app.core.config import Settings
from app.llm.catalog import ModelCatalog
from app.llm.client import LLMError, LLMRouter
from app.llm.credentials import CredentialAccess

ADDRESS = "https://models.example.org/v1"
PUBLIC, PRIVATE = "93.184.215.14", "10.0.0.7"


def settings(**values) -> Settings:
    # pydantic-settings' _env_file is not in the generated signature.
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def deployed() -> Settings:
    return settings(
        environment="staging", log_pseudonym_secret="a", study_export_secret="b"
    )


def stored(
    provider="openai", base_url: str | None = ADDRESS, key: str = "sk-12345678"
) -> CredentialAccess:
    return CredentialAccess(uuid.uuid4(), provider, "Mine", base_url, key)


@pytest.fixture
def network(monkeypatch):
    """Answers every request with `reply` (status, headers, body) and keeps them."""
    state: dict = {"reply": (200, {}, b""), "requests": []}

    def answer(library):
        def handle(_self, request):
            state["requests"].append(request)
            status, headers, body = state["reply"]
            return library.Response(status, headers=headers, content=body)

        return handle

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer(httpx))
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", answer(httpx2))
    return state


@pytest.fixture
def names(monkeypatch):
    """What each host name resolves to; an unknown one does not resolve."""
    table: dict[str, list[str]] = {"models.example.org": [PUBLIC]}

    def resolve(host, port, *_args, **_kwargs):
        if host not in table:
            raise socket.gaierror("unknown host")
        return [(0, 0, 0, "", (address, port)) for address in table[host]]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return table


JSON = {"content-type": "application/json"}
MODEL = b'{"id": "m1", "display_name": "M1"}'
NOT_A_LIST = {
    "html page": ({"content-type": "text/html"}, b"<html>Hello</html>"),
    "invalid json": (JSON, b"{oops"),
    "another object": (JSON, b'{"status": "ok"}'),
    "a bare list": (JSON, b"[]"),
    "no list in data": (JSON, b'{"data": {"id": "m1"}}'),
    "nothing usable": (JSON, b'{"data": [{"name": "x"}, 3]}'),
}


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("reply", NOT_A_LIST)
def test_a_reply_that_is_not_a_model_list_is_not_a_valid_key(
    network, provider, reply
) -> None:
    network["reply"] = (200, *NOT_A_LIST[reply])
    key = stored(provider, None)
    catalog = ModelCatalog(settings())

    assert catalog.check_key(key) == "unreachable"
    assert catalog.credential_models(key).reachable is False


@pytest.mark.parametrize("reply", ["html page", "invalid json", "another object"])
def test_an_openrouter_check_needs_the_details_of_the_key(network, reply) -> None:
    network["reply"] = (200, *NOT_A_LIST[reply])

    assert ModelCatalog(settings()).check_key(stored("openrouter", None)) == (
        "unreachable"
    )


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openrouter"])
@pytest.mark.parametrize("key", ["sk-contraseña", "sk-1234\x005678", "sk-1234\n5678"])
def test_a_key_no_provider_could_have_issued_is_rejected(
    network, provider, key
) -> None:
    catalog = ModelCatalog(settings())

    assert catalog.check_key(stored(provider, None, key)) == "rejected"
    assert catalog.credential_models(stored(provider, None, key)).reachable is False
    assert network["requests"] == []


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_model_list_is_a_valid_key(network, provider) -> None:
    network["reply"] = (200, JSON, b'{"data": [' + MODEL + b', {"name": "x"}]}')
    key = stored(provider, None)

    assert ModelCatalog(settings()).check_key(key) == "ok"
    source = ModelCatalog(settings()).credential_models(key)
    assert source.reachable and [m.id for m in source.models] == ["m1"]


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_refused_key_is_rejected(network, provider, status) -> None:
    network["reply"] = (status, JSON, b"{}")

    assert ModelCatalog(settings()).check_key(stored(provider, None)) == "rejected"


@pytest.mark.parametrize(
    "addresses",
    [
        [PRIVATE],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["100.64.0.1"],
        ["0.0.0.0"],  # noqa: S104  (an address to refuse, not to bind)
        ["224.0.0.1"],
        ["::1"],
        ["fd00::1"],
        ["fe80::1"],
        ["::ffff:10.0.0.7"],
        ["64:ff9b::a00:7"],
        ["2002:a00:7::1"],
        [PUBLIC, PRIVATE],
    ],
)
def test_a_deployed_server_calls_only_public_addresses(
    network, names, addresses
) -> None:
    network["reply"] = (200, JSON, b'{"data": []}')
    names["models.example.org"] = addresses

    assert ModelCatalog(deployed()).check_key(stored()) == "unreachable"
    with pytest.raises(LLMError):
        LLMRouter(deployed())._get("openai", stored()).complete_json(
            model="m1", system="s", messages=[], temperature=0
        )
    assert network["requests"] == []


def test_a_deployed_server_connects_to_the_address_it_checked(network, names) -> None:
    network["reply"] = (200, JSON, b'{"data": []}')
    names["models.example.org"] = ["2606:4700::1111", PUBLIC]

    assert ModelCatalog(deployed()).check_key(stored()) == "ok"

    [request] = network["requests"]
    assert request.url.host == PUBLIC
    assert request.headers["host"] == "models.example.org"
    assert request.extensions["sni_hostname"] == "models.example.org"


def test_a_deployed_server_calls_only_over_https(network, names) -> None:
    key = stored(base_url="http://models.example.org/v1")

    assert ModelCatalog(deployed()).check_key(key) == "unreachable"
    assert network["requests"] == []


def test_a_name_that_does_not_resolve_is_unreachable(network, names) -> None:
    names.clear()

    assert ModelCatalog(deployed()).check_key(stored()) == "unreachable"


@pytest.mark.parametrize("configured", [settings, deployed])
def test_redirects_are_not_followed(network, names, configured) -> None:
    network["reply"] = (307, {"location": "https://models.example.org/other"}, b"")

    assert ModelCatalog(configured()).check_key(stored()) == "unreachable"
    assert len(network["requests"]) == 1


def test_development_may_use_a_local_server(network) -> None:
    network["reply"] = (200, JSON, b'{"data": []}')
    key = stored(base_url="http://localhost:11434/v1")

    assert ModelCatalog(settings()).check_key(key) == "ok"
