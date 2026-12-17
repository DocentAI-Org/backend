"""Where the seed may run, with which password (spec 027, research R11)."""

import pytest

from app.core.config import Settings
from scripts.seed_dev import PASSWORD, SeedRefused, Target, finish, seed_target

REMOTE = "https://abcdefgh.supabase.co"


def _settings(**values: object) -> Settings:
    defaults: dict[str, object] = {
        "log_pseudonym_secret": "log-key",
        "study_export_secret": "export-key",
    }
    # pydantic-settings' _env_file is not in the generated signature.
    return Settings(_env_file=None, **{**defaults, **values})  # pyright: ignore[reportCallIssue]


def test_the_local_stack_uses_the_repository_password() -> None:
    target = seed_target(_settings(), {})

    assert target == Target("local", PASSWORD)


def test_staging_uses_the_password_from_its_secret() -> None:
    target = seed_target(
        _settings(environment="staging", supabase_url=REMOTE),
        {"SEED_PASSWORD": "staging-secret"},
    )

    assert target == Target("staging", "staging-secret")


def test_staging_without_its_password_is_refused() -> None:
    with pytest.raises(SeedRefused, match="SEED_PASSWORD"):
        seed_target(_settings(environment="staging", supabase_url=REMOTE), {})


@pytest.mark.parametrize("url", [REMOTE, "http://127.0.0.1:54321"])
def test_production_is_refused_whatever_its_address(url: str) -> None:
    with pytest.raises(SeedRefused, match="production"):
        seed_target(
            _settings(environment="production", supabase_url=url),
            {"SEED_PASSWORD": "any"},
        )


def test_a_remote_project_in_development_is_refused() -> None:
    with pytest.raises(SeedRefused, match="non-local"):
        seed_target(_settings(supabase_url=REMOTE), {"SEED_PASSWORD": "any"})


def test_locally_it_prints_the_access_tokens(capsys) -> None:
    finish(Target("local", PASSWORD), lambda email, password: f"token-of-{email}")

    out = capsys.readouterr().out
    assert "ADMIN=token-of-admin@docentai.local" in out
    assert "PASSWORD, scripts/seed_dev.py" in out


def test_on_staging_it_prints_no_token_or_password(capsys) -> None:
    def sign_in(email: str, password: str) -> str:
        raise AssertionError("no token is fetched on staging")

    finish(Target("staging", "staging-secret"), sign_in)

    out = capsys.readouterr().out
    assert "SEED_PASSWORD" in out
    # Existing accounts are reused, so a changed secret only reaches new ones.
    assert "existing" in out
    assert "staging-secret" not in out
    assert "=" not in out
