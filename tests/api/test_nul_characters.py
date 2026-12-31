"""Postgres text cannot hold NUL: it is dropped from what users write, never a 500."""

import pytest

from tests.api.test_ai_settings import set_course
from tests.api.test_llm_credentials import ADMIN, OPENAI, add_study
from tests.api.test_us2_courses import create_course
from tests.api.test_us2_enrolment import join
from tests.api.test_us3_material import uploaded_ready_document
from tests.api.test_us6_topics import create_topic


@pytest.mark.parametrize("path", ["admin/users", "admin/courses"])
def test_in_a_search(client, admin, path) -> None:
    response = client.get(f"/v1/{path}?q=a%00b", headers=admin.headers)

    assert response.status_code == 200


def test_in_a_class_code(client, teacher, student) -> None:
    code = create_course(client, teacher)["class_code"]

    assert join(client, student, f"{code}\x00").status_code == 200
    assert join(client, student, "\x00").status_code == 422


def test_in_the_section_of_an_assignment(client, teacher) -> None:
    course = create_course(client, teacher)
    topic = create_topic(client, teacher, course["id"], "Signos").json()
    document = uploaded_ready_document(client, teacher, course["id"])

    response = client.post(
        f"/v1/teacher/courses/{course['id']}/topic-assignments",
        headers=teacher.headers,
        json={
            "topic_id": topic["id"],
            "document_id": document["id"],
            "section": "Sec\x00ción",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["section"] == "Sección"


def test_in_a_teacher_name(client, admin) -> None:
    response = client.post(
        "/v1/admin/teachers",
        headers=admin.headers,
        json={"email": "nul@example.org", "display_name": "Prof.\x00 Elena"},
    )

    assert response.status_code == 201
    assert response.json()["user"]["display_name"] == "Prof. Elena"


def test_in_a_credential(client, admin) -> None:
    credential = add_study(client, admin, {**OPENAI, "label": "Open\x00AI"})
    assert credential["label"] == "OpenAI"

    response = client.patch(
        f"{ADMIN}/{credential['id']}",
        headers=admin.headers,
        json={"label": "U\x00NI", "offered_models": ["gpt\x00-test"]},
    )

    assert response.status_code == 200
    assert response.json()["label"] == "UNI"
    assert response.json()["offered_models"] == ["gpt-test"]


def test_in_the_instructions_for_the_ai(client, teacher) -> None:
    course = create_course(client, teacher)

    body = set_course(
        client, teacher, course["id"], instructions={"tutor": " Sé\x00 breve. "}
    )

    assert body["course"]["instructions"]["tutor"] == "Sé breve."
