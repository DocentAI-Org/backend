"""Creates the first admin of an environment (spec 027).

    ADMIN_EMAIL=… ADMIN_PASSWORD=… uv run python scripts/create_admin.py

It creates one auth account with the admin role and nothing else. Run again, it changes
nothing; an existing teacher or student account with that email is refused, never
promoted. The admin then creates teachers and students in the app.
"""

import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

# Run as a script from any directory: the app package must be importable first, hence
# the imports after this line (E402).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings  # noqa: E402 (after the path above)
from app.core.db import get_session_factory  # noqa: E402 (after the path above)
from app.core.errors import ApiError  # noqa: E402 (after the path above)
from app.integrations.auth_admin import (  # noqa: E402 (after the path above)
    AuthAdminClient,
    SupabaseAuthAdmin,
)
from app.models import Profile  # noqa: E402 (after the path above)

DISPLAY_NAME = "Admin"


class AdminRefused(Exception):
    pass


def read_inputs(environ: Mapping[str, str]) -> tuple[str, str]:
    email = environ.get("ADMIN_EMAIL", "").strip()
    password = environ.get("ADMIN_PASSWORD", "")
    if not email or not password:
        raise AdminRefused("ADMIN_EMAIL and ADMIN_PASSWORD must both be set.")
    return email, password


def create_admin(
    session: Session, auth_admin: AuthAdminClient, email: str, password: str
) -> Literal["created", "exists"]:
    """Creates the admin account, or says it exists; never promotes another account."""
    user_id = session.scalar(
        text("select id from auth.users where lower(email) = lower(:email)"),
        {"email": email},
    )
    if user_id is not None:
        profile = session.get(Profile, user_id, populate_existing=True)
        if profile is not None and profile.role == "admin":
            return "exists"
        role = profile.role if profile is not None else "profile-less"
        # A run stopped between creating the account and setting its role leaves a
        # student: deleting it in Supabase (Authentication → Users) allows a new run.
        raise AdminRefused(
            f"ADMIN_EMAIL belongs to a {role} account; not promoted. If an earlier "
            "run stopped halfway, delete that account in Supabase and run again."
        )
    user_id = auth_admin.create_user(email, password, DISPLAY_NAME)
    profile = session.get(Profile, user_id, populate_existing=True)
    assert profile is not None, "The new account has no profile"
    profile.role = "admin"
    session.commit()
    return "created"


def run(
    environ: Mapping[str, str],
    session_factory: Callable[[], Session],
    auth_admin: AuthAdminClient,
) -> int:
    try:
        email, password = read_inputs(environ)
        with session_factory() as session:
            outcome = create_admin(session, auth_admin, email, password)
    except AdminRefused as refusal:
        print(refusal, file=sys.stderr)
        return 1
    except ApiError as error:
        # The email was checked free just before, so Auth's "email taken" (it answers
        # 422 for a weak password too) is not trusted as such.
        print(
            f"Supabase Auth refused the account ({error.code}). The usual cause is "
            "ADMIN_PASSWORD not meeting the project's password rules.",
            file=sys.stderr,
        )
        return 1
    # The email and password stay out of the output, which a workflow log keeps.
    print("Admin created." if outcome == "created" else "The admin exists already.")
    return 0


def main() -> int:
    return run(os.environ, get_session_factory(), SupabaseAuthAdmin(get_settings()))


if __name__ == "__main__":
    sys.exit(main())
