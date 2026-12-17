"""The first admin of an environment (spec 027, US5, research R11)."""

import pytest
from sqlalchemy import func, select

from app.core.errors import ApiError
from app.models import Profile
from scripts.create_admin import AdminRefused, create_admin, read_inputs, run
from tests.conftest import make_token

EMAIL = "first-admin@example.org"


def _profiles(db) -> int:
    return db.scalar(select(func.count()).select_from(Profile))


def test_creates_one_admin_who_can_use_the_admin_api(client, db, auth_admin) -> None:
    before = _profiles(db)

    outcome = create_admin(db, auth_admin, EMAIL, "initial-password")

    assert outcome == "created"
    assert auth_admin.created == [EMAIL]
    assert _profiles(db) == before + 1
    admin = db.scalar(select(Profile).where(Profile.email == EMAIL))
    assert admin is not None
    assert admin.role == "admin"
    response = client.get(
        "/v1/admin/users", headers={"Authorization": f"Bearer {make_token(admin.id)}"}
    )
    assert response.status_code == 200


def test_running_it_again_changes_nothing(db, auth_admin) -> None:
    create_admin(db, auth_admin, EMAIL, "initial-password")
    before = _profiles(db)

    outcome = create_admin(db, auth_admin, EMAIL, "another-password")

    assert outcome == "exists"
    assert auth_admin.created == [EMAIL]
    assert _profiles(db) == before


@pytest.mark.parametrize("role", ["teacher", "student"])
def test_an_existing_account_is_never_promoted(db, auth_admin, role: str) -> None:
    create_admin(db, auth_admin, EMAIL, "initial-password")
    profile = db.scalar(select(Profile).where(Profile.email == EMAIL))
    assert profile is not None
    profile.role = role
    db.commit()

    with pytest.raises(AdminRefused, match=role):
        create_admin(db, auth_admin, EMAIL, "initial-password")

    db.refresh(profile)
    assert profile.role == role


@pytest.mark.parametrize(
    "environ",
    [{}, {"ADMIN_EMAIL": EMAIL}, {"ADMIN_PASSWORD": "x"}, {"ADMIN_EMAIL": " "}],
)
def test_email_and_password_are_both_required(environ: dict[str, str]) -> None:
    with pytest.raises(AdminRefused, match="ADMIN_"):
        read_inputs(environ)


def test_reads_email_and_password_from_the_environment() -> None:
    environ = {"ADMIN_EMAIL": f" {EMAIL} ", "ADMIN_PASSWORD": "initial-password"}

    assert read_inputs(environ) == (EMAIL, "initial-password")


ENVIRON = {"ADMIN_EMAIL": EMAIL, "ADMIN_PASSWORD": "initial-password"}


def test_run_says_when_the_admin_exists(session_factory, auth_admin, capsys) -> None:
    assert run(ENVIRON, session_factory, auth_admin) == 0
    assert run(ENVIRON, session_factory, auth_admin) == 0

    out = capsys.readouterr().out
    assert "Admin created." in out
    assert "The admin exists already." in out
    assert EMAIL not in out


class RefusingAuthAdmin:
    """Supabase refusing the account, e.g. a password too weak for the project."""

    def create_user(self, email: str, password: str, display_name: str):
        raise ApiError(409, "email_taken", "An account with this email already exists.")

    def delete_user(self, user_id) -> None:  # pragma: no cover - not used
        raise AssertionError


def test_run_reports_a_refusal_from_auth_without_a_traceback(
    session_factory, capsys
) -> None:
    code = run(ENVIRON, session_factory, RefusingAuthAdmin())

    assert code == 1
    err = capsys.readouterr().err
    assert "Supabase Auth refused the account" in err
    assert "password" in err
    assert "initial-password" not in err
