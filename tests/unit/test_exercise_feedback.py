"""Validation of the model's exercise feedback (spec 003 FR-002)."""

import pytest

from app.services.exercises import validate_feedback
from app.services.fragment_refs import without_fragment_refs

CODES = {"procedural", "conceptual"}
REPLY = {
    "verdict": "incorrect",
    "mistake_location": "Paso 1",
    "error_type": "procedural",
    "topic": "T2",
    "explanation": "El 2 multiplica a cada término.",
    "cited": ["F1", "f2", "F1"],
}


def check(reply: dict, fragments: int = 2, topics: int = 2):
    return validate_feedback(reply, fragments, topics, CODES)


def test_a_well_formed_reply_is_accepted() -> None:
    feedback = check(REPLY)
    assert feedback is not None
    assert feedback.verdict == "incorrect"
    assert feedback.error_type == "procedural"
    assert feedback.topic_index == 1
    assert feedback.cited_indexes == [0, 1]
    assert feedback.mistake_location == "Paso 1"


def test_replies_without_grounding_or_with_an_unknown_verdict_are_rejected() -> None:
    assert check({**REPLY, "cited": ["F5"]}) is None
    assert check({**REPLY, "cited": "F1"}) is None
    assert check({**REPLY, "verdict": "maybe"}) is None
    assert check({**REPLY, "verdict": "not_assessed"}) is None
    assert check({**REPLY, "explanation": "  "}) is None
    assert check({}) is None


def test_unknown_error_types_and_topics_are_dropped() -> None:
    feedback = check({**REPLY, "error_type": "typo", "topic": "T9"})
    assert feedback is not None
    assert feedback.error_type is None and feedback.unclassified is True
    assert feedback.topic_index is None


def test_correct_answers_carry_no_mistake() -> None:
    feedback = check({**REPLY, "verdict": "correct"})
    assert feedback is not None
    assert feedback.error_type is None
    assert feedback.unclassified is False
    assert feedback.mistake_location is None


def test_correct_answers_keep_their_topic() -> None:
    # Progress by topic counts correct exercises too (spec 007 FR-005).
    feedback = check({**REPLY, "verdict": "correct", "topic": "T1"})
    assert feedback is not None and feedback.topic_index == 0


def test_fragment_ids_are_removed_from_the_explanation() -> None:
    feedback = check(
        {
            **REPLY,
            "explanation": "Según F1, el 2 multiplica a cada término (F2). "
            "Como dice el fragmento F1, quedaría 2x - 6; ver F1 y F2.",
        }
    )
    assert feedback is not None
    assert feedback.explanation == (
        "Según el material, el 2 multiplica a cada término. "
        "Como dice el material, quedaría 2x - 6."
    )


def test_replaced_references_read_as_spanish() -> None:
    for text, expected in (
        (
            "Sigue los pasos del fragmento F1 y vuelve al fragmento F2.",
            "Sigue los pasos del material y vuelve al material.",
        ),
        (
            "Los fragmentos F1 y F2 lo explican.",
            "Los fragmentos del material lo explican.",
        ),
        ("El fragmento F1 lo explica.", "El material lo explica."),
        ("Quita el paréntesis (ver F1, F2).", "Quita el paréntesis."),
        ("Quita el paréntesis [F1].", "Quita el paréntesis."),
        ("Quita el paréntesis (según el fragmento F2).", "Quita el paréntesis."),
        ("Quita el paréntesis; véase el fragmento F3.", "Quita el paréntesis."),
    ):
        assert without_fragment_refs(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Dos fuerzas F1 = 3 N y F2 = 4 N forman un ángulo recto.",
        "¿Qué proporción sale en la F2 al cruzar dos plantas de la F1?",
        "Calcula la resultante de F1 y F2.",
        "La celda =SUMA(F1) suma el rango; pulsa F1 para la ayuda.",
        # A name used in the sentence is not a reference in its parentheses either.
        "Si F1 = 3 N, la fuerza menor (F1) apunta al norte.",
    ],
)
def test_names_that_look_like_fragment_ids_are_kept(text: str) -> None:
    assert without_fragment_refs(text) == text


@pytest.mark.parametrize("content", ["F1 = 3 N", "La fuerza F₁", r"\(F_{1}\)", "F_1"])
def test_ids_named_in_the_content_are_kept(content: str) -> None:
    text = "La fuerza mayor (F1) gana, según el material (F2)."

    assert without_fragment_refs(text, content) == (
        "La fuerza mayor (F1) gana, según el material."
    )


def test_feedback_keeps_the_names_of_the_exercise() -> None:
    reply = {**REPLY, "explanation": "La fuerza vertical (F1) se resta (F2)."}

    feedback = validate_feedback(reply, 2, 2, CODES, "F1 = 3 N")

    assert feedback is not None
    assert feedback.explanation == "La fuerza vertical (F1) se resta."
