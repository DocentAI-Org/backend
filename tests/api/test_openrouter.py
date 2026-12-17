"""OpenRouter as a model provider (specs/026): the app's own router, with a recording
provider standing in for OpenRouter, so no call leaves the machine."""

from collections.abc import Iterator

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.llm.client import ChatResult, LLMError, LLMRouter, get_llm
from app.models import InteractionLog
from tests.api.helpers import COVERED_QUESTION, ask, classroom, open_conversation
from tests.fakes import hashed_embedding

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

    def complete_json(self, **kwargs) -> ChatResult:
        self.chats.append(kwargs)
        if self.fail:
            raise LLMError("429 Rate limit exceeded")
        return ChatResult(dict(REPLY), kwargs["model"], 1000, 200)

    def embed(self, model: str, texts: list[str], dimensions: int | None) -> list:
        self.embeds.append((model, texts, dimensions))
        return [hashed_embedding(t) for t in texts]

    def is_reachable(self, model: str) -> bool:
        return True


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
