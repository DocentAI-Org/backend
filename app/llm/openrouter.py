"""OpenRouter's model list, with each model's price, its key check and the prices the
interaction log costs its models with (specs/026). Chat and embeddings go through the
OpenAI-compatible client (`app.llm.client`)."""

import time
from collections.abc import Callable, Iterable
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import httpx

from app.schemas.ai_settings import ModelInfo

KeyCheck = Literal["ok", "rejected", "unreachable"]

TIMEOUT_SECONDS = 5.0
_PER_MILLION = Decimal(1_000_000)


def _per_million(value: Any) -> float | None:
    """USD per token as OpenRouter writes it, per million tokens; None when unknown or
    variable ("-1", the routers)."""
    try:
        price = Decimal(str(value))
    except InvalidOperation:
        return None
    if not price.is_finite() or price < 0:
        return None
    return float(price * _PER_MILLION)


def parse_models(payload: Any) -> list[ModelInfo]:
    """Raises ValueError when the reply is not a model list; entries without a usable
    id are left out."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise ValueError("OpenRouter's reply is not a model list.")
    models = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        pricing = item.get("pricing")
        if not isinstance(pricing, dict):
            pricing = {}
        models.append(
            ModelInfo(
                id=item["id"],
                label=item.get("name"),
                input_price_per_mtok=_per_million(pricing.get("prompt")),
                output_price_per_mtok=_per_million(pricing.get("completion")),
                # OpenRouter's own naming of its free variants.
                free=item["id"].endswith(":free"),
            )
        )
    return models


def _get(
    base_url: str, path: str, api_key: str | None, client: httpx.Client | None
) -> httpx.Response:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    url = f"{base_url.rstrip('/')}/{path}"
    if client is not None:
        return client.get(url, headers=headers, timeout=TIMEOUT_SECONDS)
    return httpx.get(url, headers=headers, timeout=TIMEOUT_SECONDS)


def fetch_models(
    base_url: str, api_key: str | None, client: httpx.Client | None = None
) -> list[ModelInfo]:
    """The chat models (OpenRouter leaves embedding models out of this list). Raises
    httpx.HTTPError, or ValueError for a reply that is not the list."""
    response = _get(base_url, "models", api_key, client)
    response.raise_for_status()
    return parse_models(response.json())


def check_key(
    base_url: str, api_key: str, client: httpx.Client | None = None
) -> KeyCheck:
    """The model list is public, so only this endpoint tells a bad key."""
    try:
        response = _get(base_url, "key", api_key, client)
    except httpx.HTTPError:
        return "unreachable"
    if response.status_code in (401, 403):
        return "rejected"
    if not response.is_success:
        return "unreachable"
    try:
        reply = response.json()
    except ValueError:
        return "unreachable"
    # A page or another object is not the key's details: something else answered.
    known = isinstance(reply, dict) and isinstance(reply.get("data"), dict)
    return "ok" if known else "unreachable"


class PriceTable:
    """USD per million tokens by OpenRouter model, from its public list. Read without
    network; refreshed before OpenRouter calls once it is an hour old."""

    FRESH_SECONDS = 3600.0
    RETRY_SECONDS = 60.0

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._prices: dict[str, tuple[float, float]] = {}
        self._next_fetch = 0.0

    def fill(self, models: Iterable[ModelInfo]) -> None:
        self._prices.update(
            {
                m.id: (m.input_price_per_mtok, m.output_price_per_mtok)
                for m in models
                if m.input_price_per_mtok is not None
                and m.output_price_per_mtok is not None
            }
        )
        self._next_fetch = self._clock() + self.FRESH_SECONDS

    def refresh(self, base_url: str) -> None:
        if self._clock() < self._next_fetch:
            return
        # Requests arriving meanwhile use the prices as they are.
        self._next_fetch = self._clock() + self.RETRY_SECONDS
        try:
            # Called through the module, so tests can replace it.
            self.fill(fetch_models(base_url, None))
        except (httpx.HTTPError, ValueError):
            # Kept as they were; asked again in a minute, not on every call.
            self._next_fetch = self._clock() + self.RETRY_SECONDS

    def get(self, model: str) -> tuple[float, float] | None:
        return self._prices.get(model)


PRICES = PriceTable()
