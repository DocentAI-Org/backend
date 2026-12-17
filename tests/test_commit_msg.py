"""The commit-msg hook enforces the commit conventions in CONTRIBUTING.md."""

import os
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / ".githooks" / "commit-msg"


def run_hook(tmp_path: Path, message: str, rules: str = "commit") -> int:
    message_file = tmp_path / "COMMIT_EDITMSG"
    message_file.write_text(message, encoding="utf-8")
    return subprocess.run(
        [str(HOOK), str(message_file)],
        env={**os.environ, "COMMIT_RULES": rules},
        capture_output=True,
    ).returncode


@pytest.mark.parametrize(
    "message",
    [
        "feat: cite the source of each tutor reply",
        "feat: T045 cite the source of each tutor reply",
        "fix: T031-T037 handle empty pages",
        "feat!: rename the topics endpoint",
        "docs: write the rules every contributor works by",
        "ci: run tests against Supabase",
        "test: check the access matrix",
        "perf: embed fragments in batches",
        "feat: responder con citas del material validado del curso\n",
        "fix: keep empty choices\n\nWhy it matters.\n\nCo-Authored-By: X <x@y.z>",
        "Merge branch 'main' into 001-api-v1-contract",
        "fixup! feat: cite the source of each tutor reply",
        "# comment from git\nchore: bump fastapi",
    ],
)
def test_valid_messages_pass(tmp_path: Path, message: str) -> None:
    assert run_hook(tmp_path, message) == 0


@pytest.mark.parametrize(
    "message",
    [
        "Add initial backend structure",
        "feat(chat): cite sources with a scope",
        "feat: Cite sources with a capital",
        "feat: T045 Cite sources with a capital after the task",
        "Feat: wrong case",
        "feat:no space",
        "feat: trailing period.",
        "style: a type that no longer exists",
        "wip: unknown type",
        "docs: " + "x" * 67,
        "docs: ñ" * 12,
        "feat: header\nbody without blank line",
    ],
)
def test_invalid_messages_fail(tmp_path: Path, message: str) -> None:
    assert run_hook(tmp_path, message) == 1


def test_header_length_counts_characters_not_bytes(tmp_path: Path) -> None:
    header = "docs: a" + "ñ" * 65  # 72 characters, 137 bytes

    assert run_hook(tmp_path, header) == 0


def test_pr_titles_name_no_task_and_no_number(tmp_path: Path) -> None:
    title = "feat: cite the source of each reply"

    assert run_hook(tmp_path, title, rules="pr-title") == 0
    assert run_hook(tmp_path, "feat: T045 cite the source", rules="pr-title") == 1
    assert run_hook(tmp_path, "feat: cite the source (#12)", rules="pr-title") == 1


def test_dependabot_titles_keep_their_capital(tmp_path: Path) -> None:
    title = "build: Bump fastapi from 0.1 to 0.2"

    assert run_hook(tmp_path, title, rules="dependabot") == 0
    assert run_hook(tmp_path, title, rules="pr-title") == 1
