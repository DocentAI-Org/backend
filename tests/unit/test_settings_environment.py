"""Deployed environments and the running commit (spec 027, research R5, R13)."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core import config
from app.core.config import Settings


def _settings(**values: object) -> Settings:
    # pydantic-settings' _env_file is not in the generated signature.
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def test_staging_refuses_the_default_secrets() -> None:
    with pytest.raises(
        ValidationError,
        match="LOG_PSEUDONYM_SECRET, STUDY_EXPORT_SECRET must be set in the staging",
    ):
        _settings(
            environment="staging",
            log_pseudonym_secret="change-me",
            study_export_secret="change-me-too",
        )


def test_staging_starts_with_its_own_secrets() -> None:
    settings = _settings(
        environment="staging",
        log_pseudonym_secret="log-key",
        study_export_secret="export-key",
    )

    assert settings.environment == "staging"


@pytest.fixture
def build_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "BUILD_COMMIT"
    monkeypatch.setattr(config, "BUILD_COMMIT_FILE", path)
    monkeypatch.delenv("GIT_COMMIT", raising=False)
    return path


def test_running_commit_is_unknown_without_variable_or_file(build_file: Path) -> None:
    assert _settings().running_commit is None


def test_running_commit_comes_from_the_build_file(build_file: Path) -> None:
    build_file.write_text("3f9c2e1a\n")

    assert _settings().running_commit == "3f9c2e1a"


def test_git_commit_wins_over_the_build_file(build_file: Path) -> None:
    build_file.write_text("3f9c2e1a\n")

    assert _settings(git_commit="abc1234").running_commit == "abc1234"


def test_an_empty_build_file_is_unknown(build_file: Path) -> None:
    build_file.write_text("\n")

    assert _settings().running_commit is None


def test_a_refusal_does_not_print_the_settings_given() -> None:
    # The error reaches the deployment's logs (spec 027, SC-005): only one secret is
    # missing, and the one that is set must not be shown.
    with pytest.raises(ValidationError, match="LOG_PSEUDONYM_SECRET") as refusal:
        _settings(
            environment="staging",
            log_pseudonym_secret="change-me",
            study_export_secret="real-export-secret",
        )

    assert "real-export-secret" not in str(refusal.value)
