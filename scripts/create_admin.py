"""Creates the first admin of an environment (spec 027).

    ADMIN_EMAIL=… ADMIN_PASSWORD=… uv run python scripts/create_admin.py

It creates one auth account with the admin role and nothing else. Run again, it changes
nothing; an existing teacher or student account with that email is refused, never
promoted. The admin then creates teachers and students in the app.
"""

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_session_factory  # noqa: E402
from app.integrations.auth_admin import AuthAdminClient, SupabaseAuthAdmin  # noqa: E402
from app.models import Profile  # noqa: E402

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
        raise AdminRefused(f"ADMIN_EMAIL belongs to a {role} account; not promoted.")
    user_id = auth_admin.create_user(email, password, DISPLAY_NAME)
    profile = session.get(Profile, user_id, populate_existing=True)
    assert profile is not None, "The new account has no profile"
    profile.role = "admin"
    session.commit()
    return "created"


def main() -> int:
    try:
        email, password = read_inputs(os.environ)
        with get_session_factory()() as session:
            outcome = create_admin(
                session, SupabaseAuthAdmin(get_settings()), email, password
            )
    except AdminRefused as refusal:
        print(refusal, file=sys.stderr)
        return 1
    # The email and password stay out of the output, which a workflow log keeps.
    print("Admin created." if outcome == "created" else "The admin exists already.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
