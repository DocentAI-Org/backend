"""Grounded tutor replies (S1, S2, S3; AGENTS.md I and V; research R4-R6)."""

import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError, not_found
from app.core.types import InteractionKind
from app.llm.client import LLMClient, LLMError
from app.llm.prompts import as_attribute, as_data, load_labels, load_prompt
from app.models import (
    Citation,
    Conversation,
    Enrolment,
    Message,
    TutorSettings,
)
from app.schemas import chat as schemas
from app.services import adaptation, ai_settings, allowance, consent, interactions
from app.services.ai_settings import InEffect
from app.services.fragment_refs import without_fragment_refs
from app.services.retrieval import Hit, retrieve

logger = logging.getLogger(__name__)
# A tutor reply: one of the model's two kinds, or no_source when it is not grounded.
ReplyKind = Literal["answer", "hint", "no_source"]
REPLY_KINDS = {"answer", "hint"}
HISTORY_CHARS = 1000
# Two searches, an answer and its correction, each tried twice by the provider's client.
MODEL_ATTEMPTS = 8
# Between giving up on a reply and letting the student retry it.
RETRY_MARGIN = timedelta(minutes=1)


# --- Views shared with the teacher review --------------------------------------


def citation_view(citation: Citation) -> schemas.Citation:
    fragment = citation.fragment
    available = (
        fragment is not None
        and not fragment.excluded
        and fragment.document.validation_status == "validated"
    )
    return schemas.Citation(
        fragment_id=citation.fragment_id,
        document_name=citation.document_name,
        location_label=citation.location_label,
        passage=fragment.text if available and fragment else None,
        available=available,
    )


def message_view(message: Message) -> schemas.StudentMessage:
    flag = message.flag
    return schemas.StudentMessage(
        id=message.id,
        author=message.author,
        kind=message.kind,
        status=message.status,
        text=message.text,
        hint_number=message.hint_number,
        request_solution=message.request_solution,
        counts_toward_limit=message.counts_toward_limit,
        created_at=message.created_at,
        citations=[citation_view(c) for c in message.citations],
        correction=schemas.Correction(text=flag.correction, reviewed_at=flag.updated_at)
        if flag
        else None,
        adaptation=schemas.Adaptation(**message.adaptation)
        if message.adaptation
        else None,
    )


# --- Grounding --------------------------------------------------------------------


@dataclass(frozen=True)
class GroundedReply:
    kind: ReplyKind
    text: str
    cited_indexes: list[int] = field(default_factory=list)
    is_problem: bool = False


_FRAGMENT_REF = re.compile(r"F([0-9]{1,3})", re.IGNORECASE)


def cited_fragment_indexes(cited: list, fragment_count: int) -> list[int]:
    """Indexes of the given fragments ("F1", "F2"...) that the model cites."""
    indexes: list[int] = []
    for ref in cited:
        match = _FRAGMENT_REF.fullmatch(ref) if isinstance(ref, str) else None
        if match is None:
            continue
        index = int(match.group(1)) - 1
        if 0 <= index < fragment_count and index not in indexes:
            indexes.append(index)
    return indexes


def ground_reply(data: dict, fragment_count: int, content: str = "") -> GroundedReply:
    """Accepts a model reply only if it cites fragments it was actually given, and hides
    its references to them (`content` is what the model read).

    Anything unexpected in the model output becomes `no_source`, never an error.
    """
    kind = data.get("kind")
    text = data.get("text")
    cited = data.get("cited")
    if not isinstance(kind, str) or kind not in REPLY_KINDS:
        return GroundedReply("no_source", "")
    if not isinstance(text, str) or not text.strip() or not isinstance(cited, list):
        return GroundedReply("no_source", "")
    indexes = cited_fragment_indexes(cited, fragment_count)
    text = without_fragment_refs(text, content)
    if not indexes or not text:
        return GroundedReply("no_source", "")
    return GroundedReply(
        cast(ReplyKind, kind),  # checked against REPLY_KINDS above
        text.strip(),
        indexes,
        is_problem=data.get("is_problem") is True,
    )


def solution_allowed(tutor_settings: TutorSettings, request_solution: bool) -> bool:
    policy = tutor_settings.solution_policy
    return policy == "direct" or (policy == "hints_first" and request_solution)


def no_source_text(settings: Settings) -> str:
    return load_labels("messages", settings.tutor_language)["no_source"]


TEACHER_TAG = "instrucciones_profesor"


def teacher_block(settings: Settings, text: str | None) -> str:
    """The teacher's instructions (spec 019), after the rules and before the reply
    format (text after the format made a small model drop "cited"). They are data in
    their own block, which they cannot close."""
    clean = as_data((text or "").strip())
    if not clean:
        return ""
    label = load_labels("policies", settings.tutor_language)["teacher_instructions"]
    return f"\n\n{label}\n<{TEACHER_TAG}>\n{clean}\n</{TEACHER_TAG}>"


def build_system_prompt(
    settings: Settings,
    tutor_settings: TutorSettings,
    request_solution: bool,
    note: str | None = None,
    teacher: str | None = None,
) -> str:
    """The adaptation note (spec 013) is one more rule, before the reply format; the
    teacher's instructions (spec 019) follow the rules."""
    labels = load_labels("policies", settings.tutor_language)
    policy = labels[f"policy.{tutor_settings.solution_policy}"]
    if request_solution and tutor_settings.solution_policy != "hints_only":
        policy = f"{policy} {labels['policy.solution_requested']}"
    return load_prompt("tutor_system", settings.tutor_language).format(
        level=labels[f"level.{tutor_settings.level}"],
        tone=labels[f"tone.{tutor_settings.tone}"],
        policy=policy,
        adaptation=f"\n7. {note}" if note else "",
        teacher=teacher_block(settings, teacher),
    )


def build_messages(
    history: list[Message], hits: list[Hit], question: str
) -> list[dict[str, str]]:
    """Only course material and message texts: no names, emails or ids."""
    turns = [
        {
            "role": "user" if m.author == "student" else "assistant",
            "content": as_data(m.text[:HISTORY_CHARS]),
        }
        for m in history
    ]
    turns.append(
        {
            "role": "user",
            "content": f"{material_block(hits)}\n\n"
            f"<pregunta>\n{as_data(question)}\n</pregunta>",
        }
    )
    return turns


def material_block(hits: list[Hit], topic_refs: list[str | None] | None = None) -> str:
    """The retrieved fragments, numbered F1, F2... so the model can cite them, with
    the topic of each one when given (spec 009)."""
    refs = topic_refs or [None] * len(hits)
    material = "\n\n".join(
        f'<fragmento id="F{i}" fuente="'
        + as_attribute(f"{hit.document_name}, {hit.fragment.location_label}")
        + '"'
        + (f' tema="{ref}"' if ref else "")
        + f">\n{as_data(hit.fragment.text)}\n</fragmento>"
        for i, (hit, ref) in enumerate(zip(hits, refs, strict=True), start=1)
    )
    return f"<material>\n{material}\n</material>"


def content_text(hits: list[Hit], *texts: str) -> str:
    """The material and texts given to the model, without its prompt's own marks."""
    return "\n".join([*(hit.fragment.text for hit in hits), *texts])


# --- Conversation flow ------------------------------------------------------------


def get_conversation(
    session: Session, enrolment: Enrolment, conversation_id: uuid.UUID
) -> Conversation:
    conversation = session.get(Conversation, conversation_id)
    if (
        conversation is None
        or conversation.course_id != enrolment.course_id
        or conversation.student_id != enrolment.student_id
    ):
        raise not_found("Conversation")
    return conversation


def conversation_messages(
    session: Session, conversation_id: uuid.UUID
) -> list[Message]:
    return list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at, Message.id)
        ).all()
    )


def _history(
    session: Session, conversation: Conversation, exclude: uuid.UUID, limit: int
) -> list[Message]:
    rows = session.scalars(
        select(Message)
        .where(
            Message.conversation_id == conversation.id,
            Message.status == "sent",
            Message.id != exclude,
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit)
    ).all()
    return list(reversed(rows))


def _longest_reply(settings: Settings) -> timedelta:
    return timedelta(seconds=MODEL_ATTEMPTS * settings.llm_timeout_seconds)


def _too_late(settings: Settings, started: float) -> bool:
    """The question may already belong to a retry: this attempt must not touch it."""
    return time.perf_counter() - started >= _longest_reply(settings).total_seconds()


def is_abandoned(
    settings: Settings,
    conversation: Conversation,
    messages: list[Message],
    message: Message,
) -> bool:
    """A question nobody is answering any more: the process died, or could not reach the
    database to say that it failed. It was charged, and has no later reply."""
    if message.author != "student" or message.status != "sent":
        return False
    # Every attempt, retries included, sets the conversation's last_message_at.
    last_attempt = max(message.created_at, conversation.last_message_at)
    if datetime.now(UTC) - last_attempt < _longest_reply(settings) + RETRY_MARGIN:
        return False
    return not any(
        m.author == "tutor" and m.created_at > message.created_at for m in messages
    )


def message_to_retry(
    session: Session,
    settings: Settings,
    conversation: Conversation,
    message_id: uuid.UUID,
) -> Message:
    # Locked so two concurrent retries cannot both pass the checks.
    message = session.get(Message, message_id, with_for_update=True)
    if (
        message is None
        or message.conversation_id != conversation.id
        or message.author != "student"
    ):
        raise not_found("Failed message")
    if message.status != "failed":
        # A retry that held the lock has just set last_message_at.
        session.refresh(conversation)
        messages = conversation_messages(session, conversation.id)
        if not is_abandoned(settings, conversation, messages, message):
            raise not_found("Failed message")
    return message


def _next_hint_number(session: Session, conversation: Conversation) -> int:
    """One more than the hints in a row that end the whole conversation: the history
    sent to the model is cut."""
    replies = select(Message).where(
        Message.conversation_id == conversation.id, Message.author == "tutor"
    )
    last_other = (
        replies.with_only_columns(func.max(Message.created_at))
        .where(Message.kind != "hint")
        .correlate(None)
        .scalar_subquery()
    )
    hints = replies.with_only_columns(func.count()).where(
        or_(last_other.is_(None), Message.created_at > last_other)
    )
    return (session.scalar(hints) or 0) + 1


def _retrieve_for(
    session: Session,
    llm: LLMClient,
    ai: InEffect,
    course_id: uuid.UUID,
    history: list[Message],
    text: str,
) -> list[Hit]:
    """The question alone decides; inside a guided exercise (the last reply was a
    hint), a follow-up such as "no lo entiendo" also searches with the previous
    question. Joining them always would let any new question ride on the last one.
    """
    hits = retrieve(
        session,
        llm,
        course_id,
        text,
        ai.retrieval.top_k,
        ai.retrieval.min_similarity,
    )
    last = history[-1] if history else None
    if hits or last is None or last.author != "tutor" or last.kind != "hint":
        return hits
    previous = next((m.text for m in reversed(history) if m.author == "student"), "")
    return retrieve(
        session,
        llm,
        course_id,
        f"{previous}\n{text}",
        ai.retrieval.top_k,
        ai.retrieval.min_similarity,
    )


def ensure_can_message(
    session: Session, settings: Settings, enrolment: Enrolment, request_solution: bool
) -> TutorSettings:
    # Before anything is reserved or sent to the model (specs/002 FR-004).
    consent.require(session, settings, enrolment.student_id)
    if enrolment.disclosure_acknowledged_at is None:
        raise ApiError(
            409,
            "disclosure_not_acknowledged",
            "The student must acknowledge the AI tutor disclosure first.",
        )
    tutor_settings = session.get(TutorSettings, enrolment.course_id)
    assert tutor_settings is not None
    if request_solution and tutor_settings.solution_policy == "hints_only":
        raise ApiError(
            409,
            "solution_not_allowed",
            "The teacher only allows hints in this course.",
        )
    return tutor_settings


def ensure_still_allowed(
    session: Session, settings: Settings, enrolment: Enrolment
) -> None:
    """After a model call, before storing its reply: meanwhile the student may have been
    erased, withdrawn their consent or lost the course."""
    consent.require(session, settings, enrolment.student_id)
    status = session.scalar(
        select(Enrolment.status).where(Enrolment.id == enrolment.id)
    )
    if status != "active":
        raise ApiError(
            403, "enrolment_revoked", "Your enrolment in this course was revoked."
        )


def reserve_or_raise(
    session: Session, settings: Settings, ai: InEffect, enrolment: Enrolment, task: str
) -> allowance.Reservation:
    taken = allowance.reserve(
        session, settings, ai, enrolment.student_id, enrolment.course_id, task
    )
    if isinstance(taken, allowance.Reservation):
        return taken
    resets_at = allowance.resets_at(settings, taken.period)
    details = {"resets_at": resets_at.isoformat() if resets_at else None}
    if taken.scope == "daily":
        raise ApiError(
            429,
            "daily_limit_reached",
            "The daily message limit has been reached.",
            details,
        )
    raise ApiError(
        429,
        "course_limit_reached",
        "The course's message limit has been reached.",
        {**details, "period": taken.period},
    )


def allowance_view(
    session: Session,
    settings: Settings,
    ai: InEffect,
    enrolment: Enrolment,
    task: str = "tutor",
) -> schemas.Allowance:
    return allowance.read(
        session, settings, ai, enrolment.student_id, enrolment.course_id, task
    )


def send_message(
    session: Session,
    llm: LLMClient,
    settings: Settings,
    enrolment: Enrolment,
    conversation: Conversation,
    text: str,
    request_solution: bool,
    retry_of: Message | None = None,
) -> schemas.TutorExchange:
    tutor_settings = ensure_can_message(session, settings, enrolment, request_solution)
    ai = ai_settings.in_effect(session, settings, enrolment.course_id)
    if retry_of is not None and retry_of.status == "sent":
        # Abandoned: its first attempt is still charged.
        reservation = allowance.taken_at(
            settings,
            ai,
            enrolment.student_id,
            enrolment.course_id,
            retry_of.created_at,
            retry_of.counts_toward_limit,
        )
    else:
        reservation = reserve_or_raise(session, settings, ai, enrolment, "tutor")

    if retry_of is None:
        student_message = Message(
            conversation_id=conversation.id,
            author="student",
            kind="question",
            text=text,
            request_solution=request_solution,
        )
        session.add(student_message)
    else:
        student_message = retry_of
        # Its answer comes after whatever was asked since it failed.
        student_message.created_at = func.clock_timestamp()
    student_message.status = "sent"
    student_message.counts_toward_limit = reservation.period_start is not None
    conversation.last_message_at = datetime.now(UTC)
    session.flush()
    message_id = student_message.id
    # The reservation and the question are kept even if the model call is slow.
    session.commit()

    started = time.perf_counter()
    try:
        return _reply(
            session,
            llm,
            settings,
            ai,
            enrolment,
            conversation,
            tutor_settings,
            student_message,
            request_solution,
            started,
        )
    except Exception as exc:
        # Whatever went wrong after the commit, the student is not charged and
        # can retry (FR-061).
        if not isinstance(exc, (LLMError, ApiError)):
            logger.exception("Tutor reply failed for message %s", message_id)
        if _too_late(settings, started):
            session.rollback()
        else:
            _fail(session, settings, message_id, text, reservation, started)
        if isinstance(exc, ApiError):
            raise
        raise ApiError(
            503,
            "tutor_unavailable",
            "The tutor could not answer. The message did not count.",
            {"message_id": str(message_id)},
        ) from None


@dataclass
class _ModelReply:
    reply: GroundedReply
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


def _ask_model(
    llm: LLMClient,
    settings: Settings,
    ai: InEffect,
    tutor_settings: TutorSettings,
    request_solution: bool,
    history: list[Message],
    hits: list[Hit],
    text: str,
    note: str | None = None,
) -> _ModelReply:
    system = build_system_prompt(
        settings, tutor_settings, request_solution, note, ai.instruction("tutor")
    )
    messages = build_messages(history, hits, text)
    content = content_text(hits, text, *(m.text for m in history))
    route = ai.route("tutor")
    result = llm.chat_json(system, messages, task="tutor", route=route)
    outcome = _ModelReply(
        ground_reply(result.data, len(hits), content),
        result.model,
        result.input_tokens,
        result.output_tokens,
    )
    reply = outcome.reply
    if (
        reply.kind != "answer"
        or not reply.is_problem
        or solution_allowed(tutor_settings, request_solution)
    ):
        return outcome

    # The policy forbids a full solution here (FR-054): ask once more, then fall
    # back to a generic hint on the same cited material.
    labels = load_labels("messages", settings.tutor_language)
    retry = llm.chat_json(
        f"{system}\n\n{labels['hint_reminder']}", messages, task="tutor", route=route
    )
    outcome.input_tokens += retry.input_tokens
    outcome.output_tokens += retry.output_tokens
    second = ground_reply(retry.data, len(hits), content)
    if second.kind == "hint":
        outcome.reply = second
    else:
        outcome.reply = GroundedReply(
            "hint", labels["hint_fallback"], reply.cited_indexes, is_problem=True
        )
    return outcome


def _reply(
    session: Session,
    llm: LLMClient,
    settings: Settings,
    ai: InEffect,
    enrolment: Enrolment,
    conversation: Conversation,
    tutor_settings: TutorSettings,
    student_message: Message,
    request_solution: bool,
    started: float,
) -> schemas.TutorExchange:
    history = _history(
        session, conversation, student_message.id, ai.retrieval.history_messages
    )
    hits = _retrieve_for(
        session, llm, ai, enrolment.course_id, history, student_message.text
    )
    focus = adaptation.focus(
        session, settings, enrolment.course_id, enrolment.student_id
    )
    note = adaptation.prompt_note(session, settings, focus)
    # No connection is held while the model answers.
    session.commit()
    answered = (
        _ask_model(
            llm,
            settings,
            ai,
            tutor_settings,
            request_solution,
            history,
            hits,
            student_message.text,
            note,
        )
        if hits
        else _ModelReply(GroundedReply("no_source", ""))
    )
    if _too_late(settings, started):
        raise LLMError("The reply took too long.")
    ensure_still_allowed(session, settings, enrolment)
    reply = answered.reply
    latency_ms = int((time.perf_counter() - started) * 1000)
    cited_hits = [hits[i] for i in reply.cited_indexes]
    tutor_message = Message(
        conversation_id=conversation.id,
        author="tutor",
        kind=reply.kind,
        text=reply.text or no_source_text(settings),
        hint_number=_next_hint_number(session, conversation)
        if reply.kind == "hint"
        else None,
        adaptation=focus.model_dump()
        if focus and reply.kind in ("answer", "hint")
        else None,
    )
    session.add(tutor_message)
    session.flush()
    session.add_all(
        Citation(
            message_id=tutor_message.id,
            fragment_id=hit.fragment.id,
            document_name=hit.document_name,
            location_label=hit.fragment.location_label,
            position=position,
        )
        for position, hit in enumerate(cited_hits, start=1)
    )
    conversation.last_message_at = datetime.now(UTC)
    interactions.record(
        session,
        settings,
        course_id=enrolment.course_id,
        student_id=enrolment.student_id,
        kind="chat",
        question=student_message.text,
        fragment_ids=[hit.fragment.id for hit in hits],
        outcome=reply.kind,
        answer=tutor_message.text,
        model=answered.model,
        input_tokens=answered.input_tokens,
        output_tokens=answered.output_tokens,
        latency_ms=latency_ms,
    )
    session.flush()
    session.refresh(tutor_message)
    return schemas.TutorExchange(
        student_message=message_view(student_message),
        tutor_message=message_view(tutor_message),
        allowance=allowance_view(session, settings, ai, enrolment),
    )


def _fail(
    session: Session,
    settings: Settings,
    message_id: uuid.UUID,
    text: str,
    reservation: allowance.Reservation,
    started: float,
) -> None:
    session.rollback()
    allowance.release(session, reservation)
    session.execute(
        update(Message)
        .where(Message.id == message_id)
        .values(status="failed", counts_toward_limit=False)
    )
    record_failure(session, settings, reservation, "chat", text, started)
    session.commit()


def record_failure(
    session: Session,
    settings: Settings,
    reservation: allowance.Reservation,
    kind: InteractionKind,
    question: str,
    started: float,
) -> None:
    """Not for a student who was erased or withdrew their consent meanwhile: nothing
    deletes the log of an erased student later."""
    if not consent.status(session, settings, reservation.student_id).given:
        return
    interactions.record(
        session,
        settings,
        course_id=reservation.course_id,
        student_id=reservation.student_id,
        kind=kind,
        question=question,
        fragment_ids=[],
        outcome="error",
        latency_ms=int((time.perf_counter() - started) * 1000),
        error_code="tutor_unavailable",
    )


def list_conversations(
    session: Session, enrolment: Enrolment, limit: int, offset: int
) -> tuple[list[schemas.StudentConversationSummary], int]:
    query = select(Conversation).where(
        Conversation.course_id == enrolment.course_id,
        Conversation.student_id == enrolment.student_id,
        # Opened but never written in: the first question was refused or lost.
        exists().where(Message.conversation_id == Conversation.id),
    )
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = session.scalars(
        query.order_by(Conversation.last_message_at.desc(), Conversation.id)
        .limit(limit)
        .offset(offset)
    ).all()
    items = []
    for conversation in rows:
        first = session.scalar(
            select(Message.text)
            .where(
                Message.conversation_id == conversation.id,
                Message.author == "student",
            )
            .order_by(Message.created_at)
            .limit(1)
        )
        items.append(
            schemas.StudentConversationSummary(
                id=conversation.id,
                started_at=conversation.started_at,
                last_message_at=conversation.last_message_at,
                preview=first[:120] if first else None,
            )
        )
    return items, total


def conversation_view(
    session: Session, settings: Settings, conversation: Conversation
) -> schemas.Conversation:
    messages = conversation_messages(session, conversation.id)
    views = []
    for message in messages:
        view = message_view(message)
        if is_abandoned(settings, conversation, messages, message):
            # So the student sees that it failed and is offered the retry.
            view.status = "failed"
        views.append(view)
    return schemas.Conversation(
        id=conversation.id,
        started_at=conversation.started_at,
        last_message_at=conversation.last_message_at,
        messages=views,
    )
