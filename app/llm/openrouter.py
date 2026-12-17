"""OpenRouter's model list, with each model's price, and its key check (specs/026).
Chat and embeddings go through the OpenAI-compatible client (`app.llm.client`)."""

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


def parse_models(payload: dict[str, Any]) -> list[ModelInfo]:
    models = []
    for item in payload.get("data", []):
        pricing = item.get("pricing") or {}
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
    """The chat models (OpenRouter leaves embedding models out of this list)."""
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
    return "ok" if response.is_success else "unreachable"
