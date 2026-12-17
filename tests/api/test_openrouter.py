"""OpenRouter as a model provider (specs/026): the app's own router, with a recording
provider standing in for OpenRouter, so no call leaves the machine."""

from collections.abc import Iterator
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.llm import openrouter
from app.llm.client import ChatResult, LLMError, LLMRouter, get_llm
from app.models import InteractionLog, LLMCredential
from tests.api.helpers import COVERED_QUESTION, ask, classroom, open_conversation
from tests.api.test_ai_settings import NO_MODELS, set_course
from tests.api.test_llm_credentials import (
    ADMIN,
    add_study,
    allow_teacher_keys,
    own_path,
    sources,
)
from tests.api.test_us2_courses import create_course
from tests.api.test_us3_material import MARKDOWN, upload
from tests.api.test_us7_exercises import MISTAKE, submit
from tests.fakes import FakeCatalog, hashed_embedding

FREE = "meta-llama/llama-3.3-70b-instruct:free"
REPLY = {
    "kind": "answer",
    "text": "Según el material, se resta 3 y se divide entre 2.",
    "cited": ["F1"],
}


class RecordingProvider:
    """Answers like the fake LLM and keeps every call."""

    def __init__(self) -> None:
        self.chats: list[dict] = []
        self.embeds: list[tuple[str, list[str], int | None]] = []
        self.fail = False
        self.size = 1024

    def complete_json(self, **kwargs) -> ChatResult:
        self.chats.append(kwargs)
        if self.fail:
            raise LLMError("429 Rate limit exceeded")
        return ChatResult(dict(REPLY), kwargs["model"], 1000, 200)

    def embed(self, model: str, texts: list[str], dimensions: int | None) -> list:
        self.embeds.append((model, texts, dimensions))
        return [hashed_embedding(t)[: self.size] for t in texts]

    def is_reachable(self, model: str) -> bool:
        return True


@pytest.fixture(autouse=True)
def price_list(monkeypatch) -> dict:
    """OpenRouter's public list, as the fake catalogue has it; `fail` makes it
    unreachable. A fresh price table for each test."""
    state = {"fail": False}

    def fetch(base_url, api_key, client=None):
        if state["fail"]:
            raise httpx.ConnectError("no route")
        return list(FakeCatalog.OPENROUTER_MODELS)

    monkeypatch.setattr(openrouter, "fetch_models", fetch)
    monkeypatch.setattr(openrouter, "PRICES", openrouter.PriceTable())
    return state


@pytest.fixture
def providers() -> dict[str, RecordingProvider]:
    return {"ollama": RecordingProvider(), "openrouter": RecordingProvider()}


@pytest.fixture
def use_openrouter(client, providers, monkeypatch) -> Iterator:
    """Settings in the environment, as a server would have them; returns a function
    that applies them and puts the app's router in place of the fake LLM."""

    def apply(**values: str) -> LLMRouter:
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
        for name, value in values.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()
        router = LLMRouter(get_settings(), providers=dict(providers))
        client.app.dependency_overrides[get_llm] = lambda: router
        return router

    yield apply
    monkeypatch.undo()
    get_settings.cache_clear()


def chat_logs(db, course_id: str) -> list[InteractionLog]:
    return list(
        db.scalars(
            select(InteractionLog)
            .where(InteractionLog.course_id == course_id)
            .where(InteractionLog.kind == "chat")
        ).all()
    )


# --- US1: a task runs on an OpenRouter model set in configuration -------------------


def test_the_tutor_answers_through_openrouter(
    client, db, teacher, student, providers, use_openrouter
) -> None:
    use_openrouter(LLM_TUTOR_PROVIDER="openrouter", LLM_TUTOR_MODEL=FREE)
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    response = ask(
        client, student, room.course_id, conversation["id"], COVERED_QUESTION
    )

    assert response.status_code == 201, response.text
    assert [c["model"] for c in providers["openrouter"].chats] == [FREE]
    assert providers["ollama"].chats == []
    [log] = chat_logs(db, room.course_id)
    assert log.model == FREE and log.outcome == "answer"


def test_every_task_runs_on_openrouter_by_default(
    client, teacher, student, providers, use_openrouter
) -> None:
    use_openrouter(LLM_PROVIDER="openrouter", LLM_MODEL=FREE)
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    ask(client, student, room.course_id, conversation["id"], COVERED_QUESTION)

    assert [c["model"] for c in providers["openrouter"].chats] == [FREE]


def test_an_openrouter_failure_is_reported_as_the_provider_failing(
    client, db, teacher, student, providers, use_openrouter
) -> None:
    use_openrouter(LLM_TUTOR_PROVIDER="openrouter", LLM_TUTOR_MODEL=FREE)
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)
    providers["openrouter"].fail = True

    response = ask(
        client, student, room.course_id, conversation["id"], COVERED_QUESTION
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "tutor_unavailable"
    [log] = chat_logs(db, room.course_id)
    assert log.outcome == "error"
    allowance = client.get("/v1/student/allowance", headers=student.headers)
    assert allowance.json()["used"] == 0


# --- US2: the admin and teachers choose OpenRouter models in the app ----------------

OPENROUTER_KEY = "sk-or-v1-0123456789abcdef"
OPENROUTER = {
    "provider": "openrouter",
    "label": "OpenRouter UNI",
    "api_key": OPENROUTER_KEY,
}
PRICED = "qwen/qwen-2.5-7b-instruct"


def openrouter_choice(credential_id: str | None, model: str = FREE, **extra) -> dict:
    return {
        "provider": "openrouter",
        "model": model,
        "credential_id": credential_id,
        **extra,
    }


def test_the_servers_openrouter_models_are_listed_with_prices(
    client, admin, teacher, catalog
) -> None:
    course = create_course(client, teacher)
    # Without the server key the catalogue has no OpenRouter source: unit test
    # test_the_catalogue_offers_openrouter_only_with_the_servers_key.
    catalog.offer_openrouter()

    for path, user in (
        (f"/v1/teacher/courses/{course['id']}/ai-models", teacher),
        ("/v1/admin/ai-models", admin),
    ):
        body = client.get(path, headers=user.headers).json()
        [source] = [s for s in body["sources"] if s["provider"] == "openrouter"]
        models = {m["id"]: m for m in source["models"]}
        assert source["label"] == "OpenRouter" and source["credential_id"] is None
        assert models[FREE]["free"] is True
        assert models[FREE]["input_price_per_mtok"] == 0.0
        assert models[PRICED]["free"] is False
        assert (
            models[PRICED]["input_price_per_mtok"],
            models[PRICED]["output_price_per_mtok"],
        ) == (0.04, 0.1)


def test_the_admin_adds_an_openrouter_key(client, db, admin, teacher) -> None:
    body = add_study(client, admin, OPENROUTER)

    assert body["provider"] == "openrouter" and body["base_url"] is None
    assert body["key_hint"] == "…cdef"
    stored = db.scalar(select(LLMCredential.encrypted_key))
    assert stored and OPENROUTER_KEY not in stored
    course = create_course(client, teacher)
    seen = sources(client, teacher, course["id"])[body["id"]]
    assert seen["provider"] == "openrouter"
    assert {m["id"]: m["free"] for m in seen["models"]} == {FREE: True, PRICED: False}


@pytest.mark.parametrize(
    ("key", "code"),
    [("bad-key-123456", "key_rejected"), ("down-key-123456", "provider_unreachable")],
)
def test_an_openrouter_key_it_does_not_accept_is_not_stored(
    client, db, admin, key, code
) -> None:
    response = client.post(
        ADMIN, headers=admin.headers, json={**OPENROUTER, "api_key": key}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert db.scalar(select(LLMCredential.id)) is None


def test_a_course_task_runs_on_openrouter_with_a_stored_key(
    client, llm, admin, teacher, student
) -> None:
    credential = add_study(client, admin, OPENROUTER)
    room = classroom(client, teacher, student)
    choice = openrouter_choice(credential["id"], temperature=0.3, max_tokens=600)

    body = set_course(
        client, teacher, room.course_id, models={**NO_MODELS, "feedback": choice}
    )
    llm.reply = MISTAKE
    submit(client, student, room.course_id)

    assert body["effective"]["models"]["feedback"] == {
        **choice,
        "effort": None,
        "origin": "course",
    }
    route = llm.routes[-1]
    assert (route.provider, route.model) == ("openrouter", FREE)
    assert (route.temperature, route.max_tokens) == (0.3, 600)
    assert route.credential.api_key == OPENROUTER_KEY


def test_teachers_add_an_openrouter_key_only_if_allowed(client, admin, teacher) -> None:
    course = create_course(client, teacher)

    refused = client.post(
        own_path(course["id"]), headers=teacher.headers, json=OPENROUTER
    )
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "teacher_keys_disabled"

    allow_teacher_keys(client, admin)
    added = client.post(
        own_path(course["id"]), headers=teacher.headers, json=OPENROUTER
    )
    assert added.status_code == 201, added.text
    assert added.json()["provider"] == "openrouter"


# --- US3: costs come out right without setting prices -------------------------------


def test_costs_follow_openrouters_prices_and_free_models_cost_nothing(
    client, db, teacher, student, use_openrouter
) -> None:
    # The recording provider reports 1000 input and 200 output tokens per call.
    use_openrouter(
        LLM_TUTOR_PROVIDER="openrouter",
        LLM_TUTOR_MODEL=PRICED,
        LLM_FEEDBACK_PROVIDER="openrouter",
        LLM_FEEDBACK_MODEL=FREE,
    )
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    ask(client, student, room.course_id, conversation["id"], COVERED_QUESTION)
    submit(client, student, room.course_id)

    costs = {
        log.model: log.estimated_cost_usd
        for log in db.scalars(
            select(InteractionLog).where(InteractionLog.course_id == room.course_id)
        )
    }
    # 1000 × 0.04 + 200 × 0.10 per million tokens.
    assert costs == {PRICED: Decimal("0.000060"), FREE: Decimal("0")}
    usage = client.get(
        f"/v1/teacher/courses/{room.course_id}/ai-usage", headers=teacher.headers
    ).json()
    tasks = {t["task"]: t for t in usage["windows"][0]["tasks"]}
    assert tasks["tutor"]["estimated_cost_usd"] == 0.00006
    assert tasks["feedback"]["estimated_cost_usd"] == 0


def test_without_openrouters_list_the_fallback_prices_apply(
    client, db, teacher, student, use_openrouter, price_list
) -> None:
    price_list["fail"] = True
    use_openrouter(
        LLM_TUTOR_PROVIDER="openrouter",
        LLM_TUTOR_MODEL=PRICED,
        LLM_PRICE_INPUT_PER_MTOK="1",
        LLM_PRICE_OUTPUT_PER_MTOK="1",
    )
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    response = ask(
        client, student, room.course_id, conversation["id"], COVERED_QUESTION
    )

    assert response.status_code == 201, response.text
    [log] = chat_logs(db, room.course_id)
    assert log.estimated_cost_usd == Decimal("0.001200")


# --- US4: material is processed without Ollama --------------------------------------


def test_material_is_embedded_through_openrouter_and_retrieved(
    client, teacher, student, providers, use_openrouter
) -> None:
    use_openrouter(
        LLM_PROVIDER="openrouter",
        LLM_MODEL=FREE,
        LLM_EMBEDDING_PROVIDER="openrouter",
        LLM_EMBEDDING_MODEL="baai/bge-m3",
    )
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    response = ask(
        client, student, room.course_id, conversation["id"], COVERED_QUESTION
    )

    embedded = providers["openrouter"].embeds
    assert embedded and {model for model, _, _ in embedded} == {"baai/bge-m3"}
    assert {dimensions for _, _, dimensions in embedded} == {None}
    assert providers["ollama"].embeds == [] and providers["ollama"].chats == []
    assert response.status_code == 201, response.text
    assert response.json()["tutor_message"]["citations"]


def test_an_openrouter_key_takes_no_address(client, db, admin) -> None:
    response = client.post(
        ADMIN,
        headers=admin.headers,
        json={**OPENROUTER, "base_url": "https://elsewhere.example/v1"},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert db.scalar(select(LLMCredential.id)) is None


def test_configured_prices_win_over_openrouters(
    client, db, teacher, student, use_openrouter
) -> None:
    use_openrouter(
        LLM_TUTOR_PROVIDER="openrouter",
        LLM_TUTOR_MODEL=PRICED,
        LLM_PRICES=f'{{"{PRICED}": [1.0, 1.0]}}',
    )
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    ask(client, student, room.course_id, conversation["id"], COVERED_QUESTION)

    [log] = chat_logs(db, room.course_id)
    assert log.estimated_cost_usd == Decimal("0.001200")


def test_openrouter_vectors_of_another_size_fail_the_document(
    client, teacher, providers, use_openrouter
) -> None:
    use_openrouter(LLM_EMBEDDING_PROVIDER="openrouter")
    providers["openrouter"].size = 768
    course = create_course(client, teacher)

    accepted = upload(client, teacher, course["id"], "e.md", MARKDOWN).json()
    document = client.get(
        f"/v1/teacher/courses/{course['id']}/documents/{accepted['id']}",
        headers=teacher.headers,
    ).json()

    assert document["processing_status"] == "error"
    assert document["error_reason"] == "processing_failed"
    assert document["fragment_count"] == 0
