"""A slow or dying model provider: no database connection waits for it, nothing is
stored about a student who left meanwhile, and a reply lost with its process can be
retried."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Conversation, Message
from app.services import tutor
from tests.api.helpers import COVERED_QUESTION, ask, classroom, open_conversation
from tests.api.test_ai_tools import trial_path
from tests.api.test_mistake_review import REVIEW, ask_review
from tests.api.test_quiz_questions import DRAFTS, generate, topic_with_material
from tests.api.test_repeated_mistakes import repeated_room
from tests.api.test_student_erasure import log_count
from tests.api.test_us3_material import upload
from tests.api.test_us6_topics import create_topic
from tests.api.test_us7_exercises import EXERCISE, MISTAKE, submit


def test_a_session_holds_a_connection_only_during_a_transaction(engine) -> None:
    """What `waits` relies on: the tests share one connection, so the pool itself says
    nothing there."""
    pooled = create_engine(engine.url)
    with Session(pooled) as session:
        session.execute(text("select 1"))
        assert session.in_transaction() and pooled.pool.checkedout() == 1  # type: ignore[attr-defined]
        session.commit()
        assert not session.in_transaction() and pooled.pool.checkedout() == 0  # type: ignore[attr-defined]
    pooled.dispose()


@pytest.fixture
def waits(session_factory, db, llm, monkeypatch) -> list[tuple[str, int]]:
    """Every call to the provider, with the sessions that held a connection then."""
    seen: set[Session] = set()
    event.listen(session_factory, "after_begin", lambda s, *_: seen.add(s))
    calls: list[tuple[str, int]] = []

    def watch(name: str) -> None:
        original = getattr(llm, name)

        def call(*args, **kwargs):
            holding = [s for s in seen if s is not db and s.in_transaction()]
            calls.append((name, len(holding)))
            return original(*args, **kwargs)

        monkeypatch.setattr(llm, name, call)

    watch("embed")
    watch("chat_json")
    return calls


def _held(waits, expected: list[str]) -> None:
    assert [name for name, _ in waits] == expected
    assert [held for _, held in waits] == [0] * len(expected)


def test_the_tutor_waits_without_a_connection(
    client, teacher, student, llm, waits
) -> None:
    room = classroom(client, teacher, student)
    client.put(
        f"/v1/teacher/courses/{room.course_id}/tutor-settings",
        headers=teacher.headers,
        json={"level": "basic", "tone": "friendly", "solution_policy": "hints_only"},
    )
    conversation = open_conversation(client, student, room.course_id)
    llm.reply = {"kind": "hint", "text": "Piensa.", "cited": ["F1"]}
    ask(client, student, room.course_id, conversation["id"], COVERED_QUESTION)
    waits.clear()
    llm.reply = {"kind": "answer", "text": "x", "cited": ["F1"], "is_problem": True}

    # A follow-up searches twice, and a forbidden solution asks the model twice.
    answer = ask(client, student, room.course_id, conversation["id"], "No lo veo")

    assert answer.status_code == 201, answer.text
    _held(waits, ["embed", "embed", "chat_json", "chat_json"])


def test_exercises_and_reviews_wait_without_a_connection(
    client, teacher, student, llm, waits
) -> None:
    room, made = repeated_room(client, llm, teacher, student)
    waits.clear()
    llm.reply = REVIEW
    assert ask_review(client, student, room.course_id, made[2]["id"]).status_code == 201
    _held(waits, ["embed", "chat_json"])

    waits.clear()
    llm.reply = MISTAKE
    assert submit(client, student, room.course_id).status_code == 201
    _held(waits, ["embed", "chat_json"])


def test_the_teachers_tools_wait_without_a_connection(
    client, teacher, student, llm, waits
) -> None:
    room = classroom(client, teacher, student)
    topic = topic_with_material(client, teacher, room.course_id, room.document["id"])
    waits.clear()

    llm.reply = DRAFTS
    drafted = generate(client, teacher, room.course_id, topic["id"])
    assert drafted.status_code == 201, drafted.text
    _held(waits, ["embed", "chat_json", "chat_json"])

    for payload in (
        {"task": "tutor", "message": COVERED_QUESTION},
        {"task": "feedback", **EXERCISE},
    ):
        waits.clear()
        tried = client.post(
            trial_path(room.course_id), headers=teacher.headers, json=payload
        )
        assert tried.status_code == 200, tried.text
        _held(waits, ["embed", "chat_json"])


def test_processing_material_waits_without_a_connection(
    client, teacher, student, waits
) -> None:
    room = classroom(client, teacher, student)
    create_topic(client, teacher, room.course_id, "Fracciones")
    waits.clear()

    material = b"# Fracciones\n\nLas fracciones tienen numerador y denominador.\n"
    upload(client, teacher, room.course_id, "f.md", material)

    # Its fragments, then the headings and the topic names of the suggestions.
    _held(waits, ["embed", "embed", "embed"])


# --- What changed while the model was answering -----------------------------------


def _meanwhile(llm, reply: dict, action) -> None:
    def answer(*_):
        action()
        return reply

    llm.reply = answer


ANSWER = {"kind": "answer", "text": "Se divide entre 2.", "cited": ["F1"]}


def test_nothing_is_stored_about_a_student_erased_meanwhile(
    client, db, admin, teacher, student, llm
) -> None:
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    def erase() -> None:
        path = f"/v1/admin/students/{student.id}"
        assert client.delete(path, headers=admin.headers).status_code == 200

    _meanwhile(llm, ANSWER, erase)
    lost = ask(client, student, room.course_id, conversation["id"], COVERED_QUESTION)

    assert lost.status_code == 409, lost.text
    assert log_count(db, student.id) == 0
    assert db.get(Conversation, conversation["id"]) is None


def test_consent_withdrawn_meanwhile_discards_the_answers(
    client, db, teacher, student, llm
) -> None:
    room, made = repeated_room(client, llm, teacher, student)
    conversation = open_conversation(client, student, room.course_id)
    logged = log_count(db, student.id)

    def revoke() -> None:
        gone = client.delete("/v1/student/consent", headers=student.headers)
        assert gone.status_code == 200, gone.text

    attempts = (
        (
            ANSWER,
            lambda: ask(
                client, student, room.course_id, conversation["id"], COVERED_QUESTION
            ),
        ),
        (MISTAKE, lambda: submit(client, student, room.course_id)),
        (REVIEW, lambda: ask_review(client, student, room.course_id, made[2]["id"])),
    )
    for reply, attempt in attempts:
        client.post("/v1/student/consent", headers=student.headers)
        _meanwhile(llm, reply, revoke)
        refused = attempt()
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "consent_required"

    assert log_count(db, student.id) == logged
    message = db.scalars(
        select(Message).where(Message.conversation_id == conversation["id"])
    ).one()
    assert (message.status, message.counts_toward_limit) == ("failed", False)
    used = client.get("/v1/student/allowance", headers=student.headers).json()["used"]
    assert used == 3


# --- A reply lost with its process --------------------------------------------------


def _retry(client, student, course_id: str, conversation_id: str, message_id: str):
    return client.post(
        f"/v1/student/courses/{course_id}/conversations/{conversation_id}"
        f"/messages/{message_id}/retry",
        headers=student.headers,
    )


def _read(client, student, course_id: str, conversation_id: str) -> dict:
    return client.get(
        f"/v1/student/courses/{course_id}/conversations/{conversation_id}",
        headers=student.headers,
    ).json()


def _used(client, student, course_id: str) -> tuple[int, int]:
    """The daily ceiling's count and the course's."""
    daily = client.get("/v1/student/allowance", headers=student.headers).json()
    course = client.get(
        f"/v1/student/courses/{course_id}/allowance", headers=student.headers
    ).json()
    return daily["used"], course["used"]


@pytest.fixture
def abandoned(client, db, teacher, student, llm, monkeypatch):
    """A question whose answer was lost, and the failure too: the process died or the
    database could not be reached."""
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)

    def unreachable(*_) -> None:
        raise OSError("the database is gone")

    llm.fail_chat = True
    with monkeypatch.context() as patch:
        patch.setattr(tutor, "_fail", unreachable)
        lost = ask(
            client, student, room.course_id, conversation["id"], COVERED_QUESTION
        )
    assert lost.status_code == 500
    llm.fail_chat = False
    llm.reply = ANSWER
    message = db.scalars(
        select(Message).where(Message.conversation_id == conversation["id"])
    ).one()
    assert message.status == "sent"
    return room.course_id, conversation["id"], str(message.id)


def _age(db, conversation_id: str, minutes: int = 30) -> None:
    then = datetime.now(UTC) - timedelta(minutes=minutes)
    db.execute(
        update(Message)
        .where(Message.conversation_id == conversation_id)
        .values(created_at=then)
    )
    db.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id)
        .values(last_message_at=then)
    )
    db.commit()


def test_a_question_whose_process_died_is_retried_without_a_new_charge(
    client, db, student, abandoned
) -> None:
    course_id, conversation_id, message_id = abandoned
    assert _used(client, student, course_id) == (1, 1)
    # It may still be answered.
    assert _retry(client, student, *abandoned).status_code == 404
    [shown] = _read(client, student, course_id, conversation_id)["messages"]
    assert shown["status"] == "sent"

    _age(db, conversation_id)

    [shown] = _read(client, student, course_id, conversation_id)["messages"]
    assert shown["status"] == "failed"
    retried = _retry(client, student, *abandoned)
    assert retried.status_code == 201, retried.text
    assert retried.json()["student_message"]["id"] == message_id
    assert retried.json()["student_message"]["counts_toward_limit"] is True
    assert _used(client, student, course_id) == (1, 1)
    # Answered: not again.
    _age(db, conversation_id)
    db.execute(
        update(Message)
        .where(Message.conversation_id == conversation_id, Message.author == "tutor")
        .values(created_at=func.now())
    )
    db.commit()
    assert _retry(client, student, *abandoned).status_code == 404


def test_a_retry_that_fails_gives_the_first_charge_back(
    client, db, student, llm, abandoned
) -> None:
    course_id, conversation_id, _ = abandoned
    _age(db, conversation_id, minutes=15)
    llm.fail_chat = True

    assert _retry(client, student, *abandoned).status_code == 503

    assert _used(client, student, course_id) == (0, 0)
    # From here on it is a failed message like any other: retrying it counts.
    llm.fail_chat = False
    assert _retry(client, student, *abandoned).status_code == 201
    assert _used(client, student, course_id) == (1, 1)


def test_a_retry_under_way_cannot_be_retried(
    client, db, student, llm, abandoned
) -> None:
    _, conversation_id, _ = abandoned
    _age(db, conversation_id)
    second: list[int] = []
    _meanwhile(
        llm,
        ANSWER,
        lambda: second.append(_retry(client, student, *abandoned).status_code),
    )

    assert _retry(client, student, *abandoned).status_code == 201
    assert second == [404]


def test_a_reply_that_comes_too_late_leaves_the_question_to_its_retry(
    client, db, teacher, student, llm, monkeypatch
) -> None:
    room = classroom(client, teacher, student)
    conversation = open_conversation(client, student, room.course_id)
    _meanwhile(
        llm,
        ANSWER,
        lambda: monkeypatch.setattr(get_settings(), "llm_timeout_seconds", 0.0),
    )

    late = ask(client, student, room.course_id, conversation["id"], COVERED_QUESTION)

    assert late.status_code == 503
    assert late.json()["error"]["code"] == "tutor_unavailable"
    messages = db.scalars(
        select(Message).where(Message.conversation_id == conversation["id"])
    ).all()
    # A retry may own it by now: neither answered, nor failed, nor refunded.
    assert [(m.author, m.status) for m in messages] == [("student", "sent")]
    assert _used(client, student, room.course_id) == (1, 1)
