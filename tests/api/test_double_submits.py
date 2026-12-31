"""Two requests at once: the second gets the first one's result or a 409, never a 500.

The tests share one connection, so the other request is run in the middle of this one:
just before a statement, or in place of a step.
"""

from contextlib import contextmanager

import pytest
from sqlalchemy import event, func, select

from app.models import Enrolment, MistakeReview, TeacherFlag
from app.services import quizzes, reviews
from tests.api.helpers import (
    COVERED_QUESTION,
    ask,
    classroom,
    open_conversation,
)
from tests.api.test_ai_settings import NO_MODELS
from tests.api.test_course_tags import TAGS, new_tag
from tests.api.test_course_test_setup import set_phase
from tests.api.test_course_test_taking import answers, ready, submit  # noqa: F401  (fixture)
from tests.api.test_list_tools import join
from tests.api.test_mistake_review import REVIEW, allowance_used, ask_review
from tests.api.test_quiz_questions import draft
from tests.api.test_quizzes import (
    RIGHT,
    WRONG,
    answer,
    quiz_room,
    start,
)
from tests.api.test_repeated_mistakes import repeated_room
from tests.api.test_us2_courses import create_course
from tests.api.test_us3_material import validated_document
from tests.api.test_us6_topics import create_topic


@pytest.fixture
def just_before(session_factory):
    """Runs `other` once, right before the first statement starting with `sql`."""

    @contextmanager
    def interleave(sql: str, other):
        pending = [other]

        def listener(_conn, _cursor, statement, *_):
            if pending and statement.startswith(sql):
                pending.pop()()

        connection = session_factory.kw["bind"]
        event.listen(connection, "before_cursor_execute", listener)
        try:
            yield
        finally:
            event.remove(connection, "before_cursor_execute", listener)
        assert not pending, f"No statement started with {sql!r}"

    return interleave


def once_before(monkeypatch, owner, name: str, other) -> None:
    """The first call to `owner.name` runs `other` first."""
    original = getattr(owner, name)
    pending = [other]

    def step(*args, **kwargs):
        if pending:
            pending.pop()()
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, step)


def test_joining_twice_at_once_gives_the_same_enrolment(
    client, db, teacher, student, just_before
) -> None:
    course = create_course(client, teacher)

    with just_before("INSERT INTO enrolments", lambda: join(client, student, course)):
        join(client, student, course)

    assert (
        db.scalar(
            select(func.count(Enrolment.id)).where(Enrolment.student_id == student.id)
        )
        == 1
    )


@pytest.mark.parametrize("target", ["messages", "submissions"])
def test_flagging_twice_at_once_keeps_the_last_correction(
    client, db, teacher, student, just_before, target
) -> None:
    room = classroom(client, teacher, student)
    if target == "messages":
        conversation = open_conversation(client, student, room.course_id)
        exchange = ask(
            client, student, room.course_id, conversation["id"], COVERED_QUESTION
        ).json()
        flagged = exchange["tutor_message"]["id"]
    else:
        flagged = client.post(
            f"/v1/student/courses/{room.course_id}/submissions",
            headers=student.headers,
            json={"problem_statement": COVERED_QUESTION, "worked_answer": "x = 2"},
        ).json()["id"]

    def flag(correction: str):
        return client.put(
            f"/v1/teacher/courses/{room.course_id}/{target}/{flagged}/flag",
            headers=teacher.headers,
            json={"category": "poor", "correction": correction},
        )

    with just_before("INSERT INTO teacher_flags", lambda: flag("Primera")):
        response = flag("Segunda")

    assert response.status_code == 200, response.text
    assert response.json()["correction"] == "Segunda"
    assert response.json()["author_name"] == teacher.display_name
    assert db.scalars(select(TeacherFlag.correction)).all() == ["Segunda"]


def test_the_same_tag_twice_at_once_is_a_conflict(client, teacher, just_before) -> None:
    with just_before("INSERT INTO course_tags", lambda: new_tag(client, teacher)):
        created = new_tag(client, teacher)

    assert created.status_code == 409
    assert created.json()["error"]["code"] == "tag_name_taken"


def test_a_tag_renamed_to_a_name_just_taken_is_a_conflict(
    client, teacher, just_before
) -> None:
    tag = new_tag(client, teacher, "Repaso").json()

    with just_before(
        "UPDATE course_tags", lambda: new_tag(client, teacher, "Trimestre")
    ):
        renamed = client.patch(
            f"{TAGS}/{tag['id']}", headers=teacher.headers, json={"name": "Trimestre"}
        )

    assert renamed.status_code == 409
    assert renamed.json()["error"]["code"] == "tag_name_taken"


@pytest.mark.parametrize("group", ["ai-settings", "pedagogy-criteria"])
def test_saving_course_settings_twice_at_once_works(
    client, teacher, just_before, group
) -> None:
    course = create_course(client, teacher)
    table = {"ai-settings": "ai_settings", "pedagogy-criteria": "pedagogy_criteria"}
    body = {"models": NO_MODELS} if group == "ai-settings" else {}

    def save():
        return client.put(
            f"/v1/teacher/courses/{course['id']}/{group}",
            headers=teacher.headers,
            json=body,
        )

    with just_before(f"INSERT INTO {table[group]}", save):
        response = save()

    assert response.status_code == 200, response.text


def test_confirming_material_already_in_the_topic_is_a_conflict(
    client, teacher
) -> None:
    course = create_course(client, teacher)
    base = f"/v1/teacher/courses/{course['id']}/topic-assignments"
    document = validated_document(client, teacher, course["id"])
    first, second = (
        create_topic(client, teacher, course["id"], name).json()
        for name in ("Ecuaciones", "Paréntesis")
    )
    _, moved = (
        client.post(
            base,
            headers=teacher.headers,
            json={"topic_id": topic["id"], "document_id": document["id"]},
        ).json()
        for topic in (first, second)
    )

    response = client.patch(
        f"{base}/{moved['id']}",
        headers=teacher.headers,
        json={"topic_id": first["id"], "status": "confirmed"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


@pytest.mark.parametrize("questions", [1, 2])
def test_the_second_of_two_answers_at_once_is_rejected(
    client, llm, teacher, student, monkeypatch, questions
) -> None:
    drafts = {"questions": [draft(f"Pregunta {n}") for n in range(questions)]}
    room, _, _ = quiz_room(client, llm, teacher, student, drafts)
    quiz = start(client, student, room.course_id).json()
    once_before(
        monkeypatch,
        quizzes.consent,
        "require",
        lambda: answer(client, student, room.course_id, quiz, RIGHT),
    )

    second = answer(client, student, room.course_id, quiz, WRONG)

    assert second.status_code == 409
    assert second.json()["error"]["code"] == (
        "quiz_completed" if questions == 1 else "not_current_question"
    )


def test_submitting_the_test_twice_at_once_counts_once(
    client,
    student,
    ready,  # noqa: F811  (the imported fixture)
    just_before,
) -> None:
    room, questions = ready
    given = answers(questions, [True] * 3)

    with just_before(
        "INSERT INTO test_attempts",
        lambda: submit(client, student, room.course_id, "pre", given),
    ):
        second = submit(client, student, room.course_id, "pre", given)

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "test_already_done"


def test_opening_a_test_twice_at_once_opens_it(
    client,
    teacher,
    ready,  # noqa: F811  (the imported fixture)
    just_before,
) -> None:
    room, _ = ready

    def open_it():
        return set_phase(client, teacher, room.course_id, "post", "open")

    with just_before("INSERT INTO test_phases", open_it):
        second = open_it()

    assert second.status_code == 200, second.text
    assert second.json()["status"] == "open"


def test_asking_for_a_review_twice_at_once_asks_the_model_once(
    client, db, llm, teacher, student, monkeypatch
) -> None:
    room, made = repeated_room(client, llm, teacher, student)
    llm.reply = REVIEW
    calls, used = len(llm.chat_calls), allowance_used(client, student)
    first = []
    once_before(
        monkeypatch,
        reviews.tutor,
        "reserve_or_raise",
        lambda: first.append(
            ask_review(client, student, room.course_id, made[2]["id"])
        ),
    )

    second = ask_review(client, student, room.course_id, made[2]["id"])

    assert (first[0].status_code, second.status_code) == (201, 200)
    assert second.json() == first[0].json()
    assert len(llm.chat_calls) == calls + 1
    assert allowance_used(client, student) == used + 1
    assert db.scalar(select(func.count(MistakeReview.id))) == 1


def test_a_failed_review_gives_the_one_another_request_got(
    client, llm, teacher, student, monkeypatch
) -> None:
    room, made = repeated_room(client, llm, teacher, student)
    used = allowance_used(client, student)
    llm.reply, llm.fail_chat = REVIEW, True
    first = []

    def other() -> None:
        llm.fail_chat = False
        first.append(ask_review(client, student, room.course_id, made[2]["id"]))

    once_before(monkeypatch, reviews.allowance, "release", other)

    second = ask_review(client, student, room.course_id, made[2]["id"])

    assert (first[0].status_code, second.status_code) == (201, 200)
    assert second.json() == first[0].json()
    assert allowance_used(client, student) == used + 1
