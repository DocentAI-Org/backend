"""Account provisioning by admins (FR-013, FR-014, research R8)."""

import logging
import secrets
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.search import matches
from app.integrations.auth_admin import AuthAdminClient
from app.models import Course, Enrolment, Profile
from app.schemas.admin import AdminCourse, PseudonymousAccount

logger = logging.getLogger(__name__)

# No ambiguous characters (0/O, 1/I/L) so codes can be read aloud or copied by hand.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def random_code(length: int) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def generate_password() -> str:
    return secrets.token_urlsafe(12)


def _load_profile(session: Session, user_id: uuid.UUID) -> Profile:
    session.expire_all()
    profile = session.get(Profile, user_id)
    if profile is None:
        raise ApiError(503, "auth_unavailable", "The new account has no profile.")
    return profile


@contextmanager
def _all_or_none(
    session: Session, auth_admin: AuthAdminClient
) -> Iterator[list[uuid.UUID]]:
    """Commits the profiles of the accounts added to the list or, on any failure,
    deletes those accounts: Auth keeps each one as soon as it is created."""
    created: list[uuid.UUID] = []
    try:
        yield created
        session.commit()
    except Exception:
        # Before the deletions, which cascade to profiles this transaction may lock.
        session.rollback()
        left = 0
        for user_id in created:
            try:
                auth_admin.delete_user(user_id)
            except Exception:
                left += 1
        if left:
            logger.warning(
                "Could not delete %d accounts of a creation that failed", left
            )
        raise


def create_teacher(
    session: Session,
    auth_admin: AuthAdminClient,
    email: str,
    display_name: str,
    password: str | None,
) -> tuple[Profile, str]:
    initial_password = password or generate_password()
    with _all_or_none(session, auth_admin) as created:
        user_id = auth_admin.create_user(email.lower(), initial_password, display_name)
        created.append(user_id)
        profile = _load_profile(session, user_id)
        profile.role = "teacher"
        profile.display_name = display_name
    return profile, initial_password


def create_pseudonymous_students(
    session: Session, auth_admin: AuthAdminClient, settings: Settings, count: int
) -> list[PseudonymousAccount]:
    accounts: list[PseudonymousAccount] = []
    with _all_or_none(session, auth_admin) as created:
        for _ in range(count):
            code = _unused_pseudonym_code(session)
            password = generate_password()
            email = f"{code.lower()}@{settings.pseudonym_email_domain}"
            user_id = auth_admin.create_user(email, password, code)
            created.append(user_id)
            profile = _load_profile(session, user_id)
            profile.pseudonym_code = code
            profile.display_name = code
            # The synthetic auth email is not personal data and is not shown anywhere.
            profile.email = None
            session.flush()
            accounts.append(
                PseudonymousAccount(
                    user_id=user_id, code=code, initial_password=password
                )
            )
    return accounts


def _unused_pseudonym_code(session: Session) -> str:
    while True:
        code = f"EST-{random_code(5)}"
        taken = session.scalar(select(Profile.id).where(Profile.pseudonym_code == code))
        if taken is None:
            return code


AdminSort = Literal["recent", "name"]


def list_users(
    session: Session,
    role: str | None,
    status: str | None,
    limit: int,
    offset: int,
    q: str | None = None,
    sort: AdminSort = "recent",
) -> tuple[list[Profile], int]:
    query = select(Profile).where(matches(q, Profile.display_name, Profile.email))
    if role:
        query = query.where(Profile.role == role)
    if status:
        query = query.where(Profile.status == status)
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = (
        (func.lower(Profile.display_name), Profile.id)
        if sort == "name"
        else (Profile.created_at.desc(), Profile.id)
    )
    rows = session.scalars(query.order_by(*order).limit(limit).offset(offset)).all()
    return list(rows), total


def list_courses(
    session: Session,
    limit: int,
    offset: int,
    q: str | None = None,
    sort: AdminSort = "recent",
) -> tuple[list[AdminCourse], int]:
    teacher_name = select(Profile.display_name).where(Profile.id == Course.teacher_id)
    found = matches(q, Course.name, teacher_name.scalar_subquery())
    total = session.scalar(select(func.count(Course.id)).where(found)) or 0
    student_count = (
        select(func.count(Enrolment.id))
        .where(Enrolment.course_id == Course.id, Enrolment.status == "active")
        .scalar_subquery()
    )
    rows = session.execute(
        select(Course, student_count)
        .where(found)
        .order_by(
            *(
                (func.lower(Course.name), Course.id)
                if sort == "name"
                else (Course.created_at.desc(), Course.id)
            )
        )
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        AdminCourse(
            id=course.id,
            name=course.name,
            teacher_name=course.teacher.display_name,
            student_count=count,
            created_at=course.created_at,
        )
        for course, count in rows
    ]
    return items, total
