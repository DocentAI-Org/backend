"""Model providers per task (spec 014): settings, routing, adapters, cost per model."""

import uuid
from types import SimpleNamespace

import anthropic
import httpx
import openai
import pytest
from pydantic import ValidationError

from app.core.config import Route, Settings
from app.llm import openrouter
from app.llm.client import (
    AnthropicProvider,
    ChatResult,
    LLMError,
    LLMRouter,
    OpenAICompatProvider,
    parse_json_reply,
)
from app.llm.credentials import CredentialAccess
from app.schemas.ai_settings import ModelInfo
from app.services.interactions import estimate_cost

ENV = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_CHAT_MODEL",
    "LLM_BASE_URL",
    "OLLAMA_BASE_URL",
    "LLM_EMBEDDING_PROVIDER",
    "LLM_FEEDBACK_PROVIDER",
    "LLM_FEEDBACK_MODEL",
    "LLM_FEEDBACK_EFFORT",
    "LLM_PRICES",
    "LLM_TUTOR_PROVIDER",
    "LLM_TUTOR_MODEL",
    "OPENROUTER_API_KEY",
    "OPENROUTER_BASE_URL",
    "LLM_PRICE_INPUT_PER_MTOK",
    "LLM_PRICE_OUTPUT_PER_MTOK",
    "LLM_EMBEDDING_MODEL",
)


@pytest.fixture
def env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)

    def make(**values: str) -> Settings:
        for name, value in values.items():
            monkeypatch.setenv(name, value)
        return Settings(_env_file=None)

    return make


# --- Settings and routing ----------------------------------------------------------


def test_by_default_every_task_runs_on_local_ollama(env) -> None:
    settings = env()

    for task in ("tutor", "feedback", "review", "questions"):
        route = settings.route(task)
        assert (route.provider, route.model, route.effort) == (
            "ollama",
            "qwen2.5:7b",
            None,
        )
    assert settings.ollama_base_url == "http://localhost:11434/v1"


def test_a_task_overrides_the_default_provider_model_and_effort(env) -> None:
    settings = env(
        LLM_PROVIDER="anthropic",
        LLM_MODEL="claude-haiku-5-5",
        LLM_FEEDBACK_PROVIDER="openai",
        LLM_FEEDBACK_MODEL="gpt-test",
        LLM_FEEDBACK_EFFORT="low",
    )

    assert settings.route("tutor") == Route("anthropic", "claude-haiku-5-5", None)
    assert settings.route("feedback") == Route("openai", "gpt-test", "low")


def test_the_old_variable_names_keep_working(env) -> None:
    settings = env(LLM_CHAT_MODEL="qwen2.5:3b", LLM_BASE_URL="http://gpu:11434/v1")

    assert settings.route("tutor").model == "qwen2.5:3b"
    assert settings.ollama_base_url == "http://gpu:11434/v1"


def test_anthropic_cannot_make_embeddings(env) -> None:
    with pytest.raises(ValidationError):
        env(LLM_EMBEDDING_PROVIDER="anthropic")


# --- OpenRouter (specs/026) ---------------------------------------------------------


def test_openrouter_is_off_and_points_at_its_api_by_default(env) -> None:
    settings = env()

    assert settings.openrouter_api_key is None
    assert settings.openrouter_base_url == "https://openrouter.ai/api/v1"


def test_a_task_or_every_task_can_run_on_openrouter(env) -> None:
    one = env(
        OPENROUTER_API_KEY="sk-or-test",
        LLM_TUTOR_PROVIDER="openrouter",
        LLM_TUTOR_MODEL="meta-llama/llama-3.3-70b-instruct:free",
    )
    assert one.route("tutor") == Route(
        "openrouter", "meta-llama/llama-3.3-70b-instruct:free", None
    )
    assert one.route("feedback").provider == "ollama"

    every = env(OPENROUTER_API_KEY="sk-or-test", LLM_PROVIDER="openrouter")
    assert {every.route(t).provider for t in ("tutor", "feedback", "review")} == {
        "openrouter"
    }


@pytest.mark.parametrize(
    "setting",
    ["LLM_PROVIDER", "LLM_TUTOR_PROVIDER", "LLM_EMBEDDING_PROVIDER"],
)
def test_openrouter_without_its_key_refuses_to_start(env, setting) -> None:
    with pytest.raises(ValidationError, match="OPENROUTER_API_KEY"):
        env(**{setting: "openrouter"})


def test_the_router_reaches_openrouter_with_its_address_and_key(env) -> None:
    router = LLMRouter(
        env(OPENROUTER_API_KEY="sk-or-server", LLM_PROVIDER="openrouter")
    )
    stored = CredentialAccess(
        uuid.uuid4(), "openrouter", "Mine", None, "sk-or-stored-1234"
    )

    server = router._get("openrouter")._client
    own = router._get("openrouter", stored)._client

    assert isinstance(router._get("openrouter"), OpenAICompatProvider)
    assert server.api_key == "sk-or-server"
    assert own.api_key == "sk-or-stored-1234"
    for client in (server, own):
        assert str(client.base_url).startswith("https://openrouter.ai/api/v1")


def test_an_openrouter_rate_limit_is_a_provider_failure() -> None:
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    limited = openai.RateLimitError(
        "Rate limit exceeded",
        response=httpx.Response(429, request=request),
        body=None,
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeMessages(error=limited))
    )

    with pytest.raises(LLMError):
        OpenAICompatProvider(client=client).complete_json(
            model="x/y:free", system="s", messages=[], temperature=0.2
        )


def test_only_openrouter_calls_refresh_its_prices(env, monkeypatch) -> None:
    refreshed: list[str] = []
    monkeypatch.setattr(
        openrouter.PRICES, "refresh", lambda base_url: refreshed.append(base_url)
    )
    router = LLMRouter(
        env(OPENROUTER_API_KEY="sk-or-test", LLM_TUTOR_PROVIDER="openrouter"),
        providers={"ollama": FakeProvider(), "openrouter": FakeProvider()},
    )

    router.chat_json("sys", [], task="feedback")
    assert refreshed == []
    router.chat_json("sys", [], task="tutor")
    assert refreshed == ["https://openrouter.ai/api/v1"]


class FakeEmbedder:
    def __init__(self, size: int = 1024) -> None:
        self.size, self.calls = size, []

    def embed(self, model: str, texts: list[str], dimensions: int | None) -> list:
        self.calls.append((model, texts, dimensions))
        return [[0.1] * self.size for _ in texts]


def test_embeddings_go_through_openrouter_without_dimensions(env) -> None:
    openrouter_embedder, ollama = FakeEmbedder(), FakeEmbedder()
    router = LLMRouter(
        env(
            OPENROUTER_API_KEY="sk-or-test",
            LLM_EMBEDDING_PROVIDER="openrouter",
            LLM_EMBEDDING_MODEL="baai/bge-m3",
        ),
        providers={"openrouter": openrouter_embedder, "ollama": ollama},
    )

    vectors = router.embed(["uno", "dos"])

    assert len(vectors) == 2 and len(vectors[0]) == 1024
    assert openrouter_embedder.calls == [("baai/bge-m3", ["uno", "dos"], None)]
    assert ollama.calls == []


def test_openrouter_vectors_of_another_size_are_refused(env) -> None:
    router = LLMRouter(
        env(OPENROUTER_API_KEY="sk-or-test", LLM_EMBEDDING_PROVIDER="openrouter"),
        providers={"openrouter": FakeEmbedder(size=768)},
    )

    with pytest.raises(LLMError, match="1024"):
        router.embed(["uno"])


def test_an_openrouter_route_without_a_key_never_sends_another_key(
    env, monkeypatch
) -> None:
    # A course chose a server OpenRouter model; the server later lost the key.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
    # Nothing may leave the machine, the price list included.
    monkeypatch.setattr(openrouter.PRICES, "refresh", lambda base_url: None)
    router = LLMRouter(env())

    with pytest.raises(LLMError, match="OPENROUTER_API_KEY"):
        router.chat_json("sys", [], route=Route("openrouter", "x/y:free", None))


class FakeEmbeddings:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=[0.1] * 1024)])


def recorded_requests(
    router: LLMRouter, name: str, credential: CredentialAccess | None = None
) -> tuple[dict, dict]:
    """The chat and embedding requests the router's own provider for `name` sends."""
    reply = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
        model="m",
        usage=None,
    )
    completions, embeddings = FakeMessages(reply), FakeEmbeddings()
    provider = router._get(name, credential)
    provider._client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions), embeddings=embeddings
    )
    provider.complete_json(model="m", system="s", messages=[], temperature=0.2)
    provider.embed("e", ["uno"], None)
    return completions.calls[0], embeddings.calls[0]


def test_openrouter_requests_ask_for_providers_that_keep_no_data(env) -> None:
    router = LLMRouter(env(OPENROUTER_API_KEY="sk-or-test"))

    chat, embedding = recorded_requests(router, "openrouter")
    local_chat, local_embedding = recorded_requests(router, "ollama")

    stored = CredentialAccess(uuid.uuid4(), "openrouter", "Mine", None, "sk-or-1234")
    own_chat, own_embedding = recorded_requests(router, "openrouter", stored)

    deny = {"provider": {"data_collection": "deny"}}
    for request in (chat, embedding, own_chat, own_embedding):
        assert request["extra_body"] == deny
    assert "extra_body" not in local_chat and "extra_body" not in local_embedding


def test_an_openrouter_call_is_logged_under_the_model_chosen(env) -> None:
    class Renaming(FakeProvider):
        """OpenRouter may answer with another name (a dated slug, no ":free")."""

        def complete_json(self, **kwargs) -> ChatResult:
            super().complete_json(**kwargs)
            return ChatResult({"ok": True}, "meta-llama/llama-3.3-70b-instruct", 1, 1)

    router = LLMRouter(
        env(
            OPENROUTER_API_KEY="sk-or-test",
            LLM_TUTOR_PROVIDER="openrouter",
            LLM_TUTOR_MODEL="meta-llama/llama-3.3-70b-instruct:free",
        ),
        providers={"openrouter": Renaming()},
    )

    result = router.chat_json("sys", [])

    assert result.model == "meta-llama/llama-3.3-70b-instruct:free"


def test_the_health_check_asks_openrouter_when_the_tutor_uses_it(env) -> None:
    ollama, openrouter = FakeProvider(), FakeProvider()
    openrouter.reachable = False
    router = LLMRouter(
        env(OPENROUTER_API_KEY="sk-or-test", LLM_TUTOR_PROVIDER="openrouter"),
        providers={"ollama": ollama, "openrouter": openrouter},
    )

    assert router.is_reachable() is False


class FakeProvider:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.reachable = True

    def complete_json(self, **kwargs) -> ChatResult:
        self.calls.append(kwargs)
        return ChatResult({"ok": True}, kwargs["model"], 1, 1)

    def is_reachable(self, model: str) -> bool:
        return self.reachable


def test_the_router_sends_each_task_to_its_provider(env) -> None:
    settings = env(
        LLM_FEEDBACK_PROVIDER="anthropic",
        LLM_FEEDBACK_MODEL="claude-sonnet-5-5",
        LLM_FEEDBACK_EFFORT="low",
    )
    ollama, claude = FakeProvider(), FakeProvider()
    router = LLMRouter(settings, providers={"ollama": ollama, "anthropic": claude})

    tutor = router.chat_json("sys", [{"role": "user", "content": "hola"}])
    feedback = router.chat_json("sys", [], temperature=0.0, task="feedback")

    assert tutor.model == "qwen2.5:7b" and ollama.calls[0]["temperature"] == 0.2
    assert feedback.model == "claude-sonnet-5-5"
    assert claude.calls[0]["effort"] == "low" and claude.calls[0]["temperature"] == 0.0


def test_a_stored_key_gets_its_own_client(env) -> None:
    router = LLMRouter(env())
    key = CredentialAccess(
        uuid.uuid4(), "openai", "Mistral", "https://api.mistral.ai/v1", "sk-own-1234"
    )

    client = router._get("openai", key)._client

    assert client.api_key == "sk-own-1234"
    assert str(client.base_url).startswith("https://api.mistral.ai/v1")
    assert router._get("openai", key) is router._get("openai", key)
    assert router._get("ollama") is not router._get("openai", key)
    assert "sk-own-1234" not in repr(key)


def test_a_course_route_replaces_the_servers(env) -> None:
    ollama = FakeProvider()
    router = LLMRouter(env(), providers={"ollama": ollama})

    router.chat_json("sys", [], route=Route("ollama", "qwen2.5:3b", None, 0.7, 500))
    router.chat_json(
        "sys", [], temperature=0.0, route=Route("ollama", "qwen2.5:3b", None)
    )

    assert [c["model"] for c in ollama.calls] == ["qwen2.5:3b", "qwen2.5:3b"]
    assert [c["temperature"] for c in ollama.calls] == [0.7, 0.0]
    assert [c["max_tokens"] for c in ollama.calls] == [500, None]


# --- Anthropic ---------------------------------------------------------------------


def message(text: str, stop_reason: str = "end_turn"):
    return SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        stop_reason=stop_reason,
        model="claude-haiku-5-5",
        usage=SimpleNamespace(input_tokens=120, output_tokens=30),
    )


class FakeMessages:
    def __init__(self, reply=None, error: Exception | None = None) -> None:
        self.reply, self.error, self.calls = reply, error, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.reply


def fake_anthropic(reply=None, error=None):
    messages, beta = FakeMessages(reply, error), FakeMessages(reply, error)
    return SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=beta))


def test_anthropic_gets_the_system_prompt_and_no_temperature() -> None:
    client = fake_anthropic(message('```json\n{"kind": "answer", "text": "Hola"}\n```'))
    provider = AnthropicProvider(client=client, max_tokens=16000, fallbacks="")

    result = provider.complete_json(
        model="claude-haiku-5-5",
        system="Eres el tutor.",
        messages=[{"role": "user", "content": "¿Qué es x?"}],
        temperature=0.0,
        effort="low",
    )

    [call] = client.messages.calls
    assert "temperature" not in call
    assert call["system"] == "Eres el tutor."
    assert call["output_config"] == {"effort": "low"}
    assert call["messages"] == [{"role": "user", "content": "¿Qué es x?"}]
    assert result == ChatResult(
        {"kind": "answer", "text": "Hola"}, "claude-haiku-5-5", 120, 30
    )


def test_anthropic_refusals_and_errors_are_llm_errors() -> None:
    refused = AnthropicProvider(
        client=fake_anthropic(message("", stop_reason="refusal")),
        max_tokens=16000,
        fallbacks="",
    )
    failing = AnthropicProvider(
        client=fake_anthropic(error=anthropic.AnthropicError("down")),
        max_tokens=16000,
        fallbacks="",
    )

    for provider in (refused, failing):
        with pytest.raises(LLMError):
            provider.complete_json(
                model="claude-haiku-5-5", system="s", messages=[], temperature=0.2
            )


def test_anthropic_fallbacks_only_on_models_that_support_them() -> None:
    client = fake_anthropic(message("{}"))
    provider = AnthropicProvider(client=client, max_tokens=16000, fallbacks="default")

    for model in ("claude-opus-5-5", "claude-haiku-5-5"):
        provider.complete_json(model=model, system="s", messages=[], temperature=0.2)

    [beta] = client.beta.messages.calls
    assert beta["model"] == "claude-opus-5-5" and beta["fallbacks"] == "default"
    assert beta["betas"] == ["server-side-fallback-2026-07-01"]
    assert [c["model"] for c in client.messages.calls] == ["claude-haiku-5-5"]


# --- OpenAI-compatible -------------------------------------------------------------


def test_openai_compatible_keeps_json_mode_and_temperature() -> None:
    reply = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"a": 1}'))],
        model="gpt-test",
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2),
    )
    completions = FakeMessages(reply)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = OpenAICompatProvider(client=client)

    result = provider.complete_json(
        model="gpt-test", system="s", messages=[], temperature=0.0, effort="low"
    )

    [call] = completions.calls
    assert call["temperature"] == 0.0
    assert call["response_format"] == {"type": "json_object"}
    assert call["messages"][0] == {"role": "system", "content": "s"}
    assert result == ChatResult({"a": 1}, "gpt-test", 10, 2)


# --- Replies and cost --------------------------------------------------------------


def test_json_replies_wrapped_in_text_or_fences_are_read() -> None:
    assert parse_json_reply('Aquí tienes:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_reply('Respuesta: {"a": {"b": 2}} fin') == {"a": {"b": 2}}


def test_cost_uses_the_price_of_the_model_that_answered(env) -> None:
    settings = env(LLM_PRICES='{"gpt-test": [1.0, 2.0]}')

    haiku = estimate_cost(settings, 1_000_000, 1_000_000, "claude-haiku-5-5")
    custom = estimate_cost(settings, 1_000_000, 1_000_000, "gpt-test")
    local = estimate_cost(settings, 1_000_000, 1_000_000, "qwen2.5:7b")

    assert (float(haiku), float(custom), float(local)) == (0.6, 3.0, 0.0)


def test_openrouter_prices_come_after_the_configured_ones(env, monkeypatch) -> None:
    table = openrouter.PriceTable()
    table.fill(
        [
            ModelInfo(
                id="x/priced", input_price_per_mtok=1.0, output_price_per_mtok=4.0
            ),
            ModelInfo(
                id="gpt-test", input_price_per_mtok=9.0, output_price_per_mtok=9.0
            ),
            ModelInfo(
                id="claude-haiku-5-5",
                input_price_per_mtok=9.0,
                output_price_per_mtok=9.0,
            ),
        ]
    )
    monkeypatch.setattr(openrouter, "PRICES", table)
    settings = env(
        LLM_PRICES='{"gpt-test": [1.0, 2.0]}',
        LLM_PRICE_INPUT_PER_MTOK="0.5",
        LLM_PRICE_OUTPUT_PER_MTOK="0.5",
    )

    def cost(model: str) -> float:
        return float(estimate_cost(settings, 1_000_000, 1_000_000, model))

    assert cost("gpt-test") == 3.0
    assert cost("claude-haiku-5-5") == 0.6
    assert cost("x/priced") == 5.0
    assert cost("x/unknown") == 1.0


def _embedding_answer(*items: tuple[int | None, float]):
    data = [SimpleNamespace(index=i, embedding=[v]) for i, v in items]
    return SimpleNamespace(
        embeddings=SimpleNamespace(create=lambda **kwargs: SimpleNamespace(data=data))
    )


def test_embeddings_follow_the_index_when_the_api_gives_it() -> None:
    provider = OpenAICompatProvider(_embedding_answer((1, 0.2), (0, 0.1)))

    assert provider.embed("e", ["uno", "dos"], None) == [[0.1], [0.2]]


def test_embeddings_keep_their_order_when_the_api_gives_no_index() -> None:
    # Some OpenAI-compatible APIs (Gemini's) leave the index out (spec 027).
    provider = OpenAICompatProvider(_embedding_answer((None, 0.1), (None, 0.2)))

    assert provider.embed("e", ["uno", "dos"], None) == [[0.1], [0.2]]
