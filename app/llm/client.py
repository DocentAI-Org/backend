"""Single entry point for chat and embedding calls (AGENTS.md V, research R1), with a
provider and model per task (specs/014): Ollama, OpenAI-compatible APIs, Anthropic and
OpenRouter (specs/026)."""

import json
import re
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Protocol

import anthropic
from openai import OpenAI, OpenAIError

from app.core.config import Effort, Provider, Route, Settings, Task, get_settings
from app.llm import openrouter, outbound
from app.llm.credentials import CredentialAccess

# A valid JSON escape, or a lone backslash: models write LaTeX (\sqrt, \() unescaped.
_ESCAPE = re.compile(r'(\\(?:u[0-9a-fA-F]{4}|["\\/bfnrt]))|\\', re.S)
# Math delimiters only; `$` is common in prices (spec 010 FR-002).
_MATH = re.compile(r"\\\(.*?\\\)|\\\[.*?\\\]", re.S)
# \frac, \times, \neq, \rightarrow, \beta read as JSON escapes. A line break or a tab is
# also real text in a formula, so only the rest of a known command restores them.
_ESCAPED_COMMAND = re.compile(
    r"(?:\n(?:abla|atural|earrow|eg|eq|ewline|exists|geq|geqslant|gtr|leftarrow|leq"
    r"|leqslant|less|mid|onumber|ot|otag|otin|parallel|rightarrow|sim|subseteq"
    r"|supseteq|warrow)"
    # After a \\ these are a new line that starts with a variable.
    r"|(?<!\\)\n(?:e|u)"
    r"|\r(?:angle|brace|brack|ceil|floor|ho|ight|ightarrow|ightharpoondown"
    r"|ightharpoonup|ightleftarrows|ightleftharpoons|m|times|vert|Vert)"
    r"|\t(?:ag|an|anh|au|binom|ext|extbf|extcolor|extit|extnormal|extrm|extsf|extstyle"
    r"|exttt|frac|g|herefore|heta|hickapprox|hicksim|hinspace|ilde|imes|o|op|riangle"
    r"|riangledown|riangleleft|riangleq|riangleright|woheadrightarrow))(?![a-zA-Z])"
)
_COMMAND_LETTER = {"\b": "b", "\f": "f", "\n": "n", "\r": "r", "\t": "t"}


# Form feed and backspace never appear in real text, so outside math too.
_ESCAPED_COMMAND_ANYWHERE = re.compile(r"[\b\f](?=[a-zA-Z])")


def _command(match: re.Match[str]) -> str:
    text = match.group(0)
    return "\\" + _COMMAND_LETTER[text[0]] + text[1:]


def _restore_math(value: Any) -> Any:
    if isinstance(value, str):
        value = _MATH.sub(lambda m: _ESCAPED_COMMAND.sub(_command, m.group(0)), value)
        return _ESCAPED_COMMAND_ANYWHERE.sub(_command, value)
    if isinstance(value, list):
        return [_restore_math(item) for item in value]
    if isinstance(value, dict):
        return {key: _restore_math(item) for key, item in value.items()}
    return value


def _json_object(content: str) -> Any:
    try:
        return json.loads(_ESCAPE.sub(lambda m: m.group(1) or "\\\\", content))
    except json.JSONDecodeError:
        return None


def parse_json_reply(content: str) -> dict[str, Any]:
    """The model's JSON object, keeping its LaTeX (spec 010); {} if unusable. Models
    without a JSON mode may wrap it in a code fence or a sentence (spec 014)."""
    data = _json_object(content)
    if data is None and "{" in content:
        data = _json_object(content[content.index("{") : content.rfind("}") + 1])
    return _restore_math(data) if isinstance(data, dict) else {}


class LLMError(Exception):
    """The provider failed, timed out, refused or returned an unusable response."""


@dataclass(frozen=True)
class ChatResult:
    data: dict[str, Any]
    model: str
    input_tokens: int
    output_tokens: int


class LLMClient(Protocol):
    @property
    def chat_model(self) -> str: ...

    def chat_json(
        self,
        system: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        task: Task = "tutor",
        route: Route | None = None,
    ) -> ChatResult: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...

    def is_reachable(self) -> bool: ...


class ChatProvider(Protocol):
    def complete_json(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, str]],
        temperature: float,
        effort: Effort | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult: ...

    def is_reachable(self, model: str) -> bool: ...


class OpenAICompatProvider:
    """Ollama, OpenAI or any OpenAI-compatible API (Mistral, vLLM...)."""

    def __init__(self, client: Any, extra_body: dict[str, Any] | None = None) -> None:
        self._client = client
        # Fields the API takes beyond OpenAI's (OpenRouter's provider preferences).
        self._extra = {"extra_body": extra_body} if extra_body else {}

    def complete_json(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, str]],
        temperature: float,
        effort: Effort | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult:
        # `effort` is Anthropic's; these models get the temperature instead.
        extra: dict[str, Any] = {"max_tokens": max_tokens} if max_tokens else {}
        extra.update(self._extra)
        try:
            response = self._client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": system}, *messages],
                response_format={"type": "json_object"},
                temperature=temperature,
                **extra,
            )
        except OpenAIError as exc:
            raise LLMError(str(exc)) from exc
        if not response.choices:
            raise LLMError("The provider returned no choices.")
        usage = response.usage
        return ChatResult(
            data=parse_json_reply(response.choices[0].message.content or ""),
            model=response.model or model,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
        )

    def embed(self, model: str, texts: list[str], dimensions: int | None) -> list:
        extra: dict[str, Any] = {"dimensions": dimensions} if dimensions else {}
        extra.update(self._extra)
        try:
            response = self._client.embeddings.create(model=model, input=texts, **extra)
        except OpenAIError as exc:
            raise LLMError(str(exc)) from exc
        items = response.data
        # Some OpenAI-compatible APIs (Gemini's) leave the index out: keep their order.
        if all(item.index is not None for item in items):
            items = sorted(items, key=lambda d: d.index)
        return [item.embedding for item in items]

    def is_reachable(self, model: str) -> bool:
        try:
            self._client.models.list(timeout=3)
            return True
        except OpenAIError:
            return False


# Claude models with a server-side fallback when they decline (Claude API).
_FALLBACK_MODELS = {
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    """Claude through the Messages API. No temperature (rejected since 2026-10-21) and
    no prefill: the prompts ask for JSON and the reply is read tolerantly."""

    def __init__(self, client: Any, max_tokens: int, fallbacks: str) -> None:
        self._client = client
        self._max_tokens = max_tokens
        self._fallbacks = fallbacks

    def complete_json(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, str]],
        temperature: float,
        effort: Effort | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult:
        request: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens or self._max_tokens,
            "system": system,
            "messages": messages,
        }
        if effort:
            request["output_config"] = {"effort": effort}
        try:
            if self._fallbacks and model in _FALLBACK_MODELS:
                response = self._client.beta.messages.create(
                    betas=[_FALLBACK_BETA], fallbacks=self._fallbacks, **request
                )
            else:
                response = self._client.messages.create(**request)
        except anthropic.AnthropicError as exc:
            raise LLMError(str(exc)) from exc
        if response.stop_reason == "refusal":
            raise LLMError("The model declined the request.")
        text = "".join(b.text for b in response.content if b.type == "text")
        return ChatResult(
            data=parse_json_reply(text),
            model=response.model or model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )

    def is_reachable(self, model: str) -> bool:
        try:
            self._client.models.retrieve(model, timeout=3)
            return True
        except anthropic.AnthropicError:
            return False


_OPENROUTER_PRIVACY = {"provider": {"data_collection": "deny"}}


def _provider(
    settings: Settings, name: Provider, credential: CredentialAccess | None = None
) -> Any:
    if name == "anthropic":
        client = anthropic.Anthropic(
            # None: the SDK reads the environment
            api_key=credential.api_key if credential else settings.anthropic_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=1,
        )
        return AnthropicProvider(
            client, settings.llm_max_tokens, settings.llm_anthropic_fallbacks
        )
    if name == "openrouter":
        base_url = settings.openrouter_base_url
        api_key = credential.api_key if credential else settings.openrouter_api_key
        # Without one the SDK would send OPENAI_API_KEY to OpenRouter: a course may
        # still name a server OpenRouter model the server no longer has a key for.
        if not api_key:
            raise LLMError("OPENROUTER_API_KEY is not set.")
    elif credential:
        base_url, api_key = (
            credential.base_url or settings.openai_base_url,
            credential.api_key,
        )
    elif name == "openai":
        base_url, api_key = settings.openai_base_url, settings.openai_api_key
    else:
        base_url, api_key = settings.ollama_base_url, settings.ollama_api_key
    client = OpenAI(
        base_url=base_url,
        api_key=api_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
        http_client=outbound.http_client(settings)
        if credential and credential.base_url
        else None,
    )
    if name == "openrouter":
        # Students' messages are not kept or trained on upstream (specs/026 FR-010).
        return OpenAICompatProvider(client, _OPENROUTER_PRIVACY)
    return OpenAICompatProvider(client)


class LLMRouter:
    """The app's LLMClient: each task goes to its provider and model (specs/014)."""

    def __init__(
        self, settings: Settings, providers: dict[str, Any] | None = None
    ) -> None:
        self._settings = settings
        self._providers: dict[str, Any] = dict(providers or {})

    def _get(self, name: Provider, credential: CredentialAccess | None = None) -> Any:
        # A credential's key never changes (it is replaced by a new one), so its id is
        # enough to reuse the client.
        key = str(credential.id) if credential else name
        if key not in self._providers:
            self._providers[key] = _provider(self._settings, name, credential)
        return self._providers[key]

    @property
    def chat_model(self) -> str:
        return self._settings.route("tutor").model

    def chat_json(
        self,
        system: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        task: Task = "tutor",
        route: Route | None = None,
    ) -> ChatResult:
        """`route` is the course's (specs/019); otherwise the server's for the task."""
        route = route or self._settings.route(task)
        provider = self._get(route.provider, route.credential)
        if route.provider == "openrouter":
            # The interaction log costs the call with these (specs/026).
            openrouter.PRICES.refresh(self._settings.openrouter_base_url)
        result = provider.complete_json(
            model=route.model,
            system=system,
            messages=messages,
            temperature=temperature if route.temperature is None else route.temperature,
            effort=route.effort,
            max_tokens=route.max_tokens,
        )
        if route.provider == "openrouter":
            # It may answer with another name (a dated slug, without ":free"): the log
            # and its cost keep the model chosen (specs/026).
            result = replace(result, model=route.model)
        return result

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        settings = self._settings
        provider = settings.llm_embedding_provider
        expected = settings.embedding_dimensions
        vectors = self._get(provider).embed(
            settings.llm_embedding_model,
            texts,
            expected if provider == "openai" else None,
        )
        if any(len(vector) != expected for vector in vectors):
            raise LLMError(
                f"Embedding model returned vectors that are not {expected}-dimensional."
            )
        return vectors

    def is_reachable(self) -> bool:
        route = self._settings.route("tutor")
        return self._get(route.provider).is_reachable(route.model)


@lru_cache
def _default_client() -> LLMRouter:
    return LLMRouter(get_settings())


def get_llm() -> LLMClient:
    return _default_client()
