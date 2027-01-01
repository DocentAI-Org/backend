"""Flows where a student or a teacher got stuck or saw something untrue."""

import uuid

from sqlalchemy import select

from app.models import Fragment, TopicAssignment
from tests.api.activity import course_with, dashboard, exercise
from tests.api.helpers import COVERED_QUESTION, ask, classroom, open_conversation
from tests.api.test_course_test_setup import add_question, set_phase
from tests.api.test_mistake_review import REVIEW, allowance_used, ask_review
from tests.api.test_repeated_mistakes import repeated_room
from tests.api.test_us2_courses import create_course
from tests.api.test_us2_enrolment import join
from tests.api.test_us6_topics import create_topic


def student_path(course_id: str, student) -> str:
    return f"/v1/teacher/courses/{course_id}/students/{student.id}"


def test_a_removed_student_can_be_let_back_in(
    client, teacher, other_teacher, student, other_student
) -> None:
    room = classroom(client, teacher, student)
    path = student_path(room.course_id, student)
    client.delete(path, headers=teacher.headers)

    foreign = client.post(f"{path}/restore", headers=other_teacher.headers)
    stranger = client.post(
        f"{student_path(room.course_id, other_student)}/restore",
        headers=teacher.headers,
    )
    restored = client.post(f"{path}/restore", headers=teacher.headers)

    assert foreign.status_code == stranger.status_code == 404
    assert restored.status_code == 204
    course = client.get(
        f"/v1/student/courses/{room.course_id}", headers=student.headers
    )
    assert course.status_code == 200


def test_a_class_code_is_accepted_however_it_is_typed(client, teacher, student) -> None:
    code = create_course(client, teacher)["class_code"]

    for typed in (code.replace("-", ""), code.replace("-", " ").lower(), f" {code} "):
        assert join(client, student, typed).status_code == 200, typed


def test_a_review_without_source_can_be_asked_again(
    client, llm, teacher, student
) -> None:
    room, made = repeated_room(client, llm, teacher, student)
    llm.reply = REVIEW | {"cited": ["F9"]}
    first = ask_review(client, student, room.course_id, made[2]["id"]).json()
    llm.reply = REVIEW

    again = ask_review(client, student, room.course_id, made[2]["id"])

    assert first["kind"] == "no_source"
    assert again.status_code == 201, again.text
    assert again.json()["kind"] == "answer"
    assert allowance_used(client, student) == 5


def test_a_retried_question_is_followed_by_its_answer(
    client, llm, teacher, student
) -> None:
    room = classroom(client, teacher, student)
    talk = open_conversation(client, student, room.course_id)["id"]
    llm.fail_chat = True
    failed = ask(client, student, room.course_id, talk, COVERED_QUESTION).json()
    llm.fail_chat = False
    ask(client, student, room.course_id, talk, f"Otra: {COVERED_QUESTION}")
    path = f"/v1/student/courses/{room.course_id}/conversations/{talk}"
    message_id = failed["error"]["details"]["message_id"]

    retry = client.post(f"{path}/messages/{message_id}/retry", headers=student.headers)

    assert retry.status_code in (200, 201), retry.text
    shown = client.get(path, headers=student.headers).json()["messages"]
    assert [m["author"] for m in shown] == ["student", "tutor", "student", "tutor"]
    assert shown[2]["id"] == message_id


def test_the_tutor_hides_its_references_to_fragments(
    client, llm, teacher, student
) -> None:
    room = classroom(client, teacher, student)
    talk = open_conversation(client, student, room.course_id)["id"]
    llm.reply = {
        "kind": "answer",
        "text": "Según F1, divide entre 2 [F1].",
        "cited": ["F1"],
    }

    reply = ask(client, student, room.course_id, talk, COVERED_QUESTION).json()

    assert reply["tutor_message"]["text"] == "Según el material, divide entre 2."


def test_conversations_never_written_in_are_not_listed(
    client, teacher, student
) -> None:
    room = classroom(client, teacher, student)
    open_conversation(client, student, room.course_id)

    for user, role in ((student, "student"), (teacher, "teacher")):
        listed = client.get(
            f"/v1/{role}/courses/{room.course_id}/conversations", headers=user.headers
        ).json()
        assert (listed["total"], listed["items"]) == (0, []), role


def test_results_leave_out_removed_students(
    client, teacher, student, other_student
) -> None:
    room = classroom(client, teacher, student)
    topic = create_topic(client, teacher, room.course_id, "Paréntesis").json()
    question = add_question(client, teacher, room.course_id, topic["id"]).json()
    set_phase(client, teacher, room.course_id, "pre", "open")
    sent = client.post(
        f"/v1/student/courses/{room.course_id}/test/pre",
        headers=student.headers,
        json={"answers": [{"question_id": question["id"], "choice": 0}]},
    )
    assert sent.status_code in (200, 201), sent.text
    client.delete(student_path(room.course_id, student), headers=teacher.headers)

    results = client.get(
        f"/v1/teacher/courses/{room.course_id}/test/results", headers=teacher.headers
    ).json()

    assert results["students"] == []
    assert [a["submitted"] for a in results["averages"]] == [0, 0]
    assert [p["submitted_count"] for p in results["phases"]] == [0, 0]


def test_a_renamed_topic_shows_its_new_name_everywhere(
    client, llm, teacher, student
) -> None:
    room, made = repeated_room(client, llm, teacher, student)
    base = f"/v1/teacher/courses/{room.course_id}"
    [topic] = [
        t
        for t in client.get(f"{base}/topics", headers=teacher.headers).json()
        if t["name"] == "Paréntesis"
    ]
    client.patch(
        f"{base}/topics/{topic['id']}",
        headers=teacher.headers,
        json={"name": "Distributiva"},
    )

    feedback = client.get(
        f"/v1/student/courses/{room.course_id}/submissions/{made[2]['id']}",
        headers=student.headers,
    ).json()
    found = client.get(
        f"{base}/submissions", headers=teacher.headers, params={"q": "distributiva"}
    ).json()

    assert feedback["topic_name"] == "Distributiva"
    assert feedback["repeated_mistake"]["topic_name"] == "Distributiva"
    assert found["total"] == 3


def test_only_confirmed_and_usable_sections_count(client, db, teacher, student) -> None:
    room = classroom(client, teacher, student)
    base = f"/v1/teacher/courses/{room.course_id}"
    topic = create_topic(client, teacher, room.course_id, "Historia").json()
    db.add(
        TopicAssignment(
            course_id=uuid.UUID(room.course_id),
            topic_id=uuid.UUID(topic["id"]),
            document_id=uuid.UUID(room.document["id"]),
            section="A section the model suggested",
            status="suggested",
        )
    )
    db.commit()
    topics = client.get(f"{base}/topics", headers=teacher.headers).json()
    for fragment in db.scalars(
        select(Fragment).where(Fragment.document_id == room.document["id"])
    ):
        fragment.excluded = True
    db.commit()

    unassigned = client.get(
        f"{base}/unassigned-material", headers=teacher.headers
    ).json()

    assert topics[0]["assignment_count"] == 0
    assert unassigned == []


def test_students_are_sorted_ignoring_accents(client, db, teacher, make_user) -> None:
    zoe = make_user("student", "Zoe")
    alvaro = make_user("student", "Álvaro")
    course = course_with(client, db, teacher, zoe, alvaro)
    for user in (zoe, alvaro):
        exercise(db, course["id"], user, days_ago=1, error_type="procedural")

    shown = dashboard(client, teacher, course["id"]).json()["errors_by_student"]

    assert [s["display_name"] for s in shown] == ["Álvaro", "Zoe"]
