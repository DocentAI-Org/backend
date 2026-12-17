"""The check after a deployment (spec 027, research R9)."""

from collections.abc import Callable

import httpx
import pytest

from scripts.check_health import main, verdict, wait

COMMIT = "3f9c2e1a"


def _body(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "status": "ok",
        "environment": "staging",
        "commit": COMMIT,
        "database": "ok",
        "llm": "ok",
        "storage": "ok",
    }
    return {**body, **changes}


def test_verdict_passes_when_ok_with_the_commit() -> None:
    assert verdict(_body(), COMMIT) is None


def test_verdict_names_the_previous_commit() -> None:
    problem = verdict(_body(commit="0ld0ld0"), COMMIT)

    assert problem is not None
    assert "0ld0ld0" in problem
    assert COMMIT in problem


def test_verdict_names_every_dependency_not_ok() -> None:
    problem = verdict(_body(status="degraded", llm="error", storage="error"), COMMIT)

    assert problem is not None
    assert "llm" in problem
    assert "storage" in problem
    assert "database" not in problem


def test_verdict_reports_an_answer_that_is_not_health() -> None:
    assert verdict({"detail": "Not Found"}, COMMIT) is not None


class Clock:
    """Time that moves only when the check sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


def _client(answers: list[Callable[[], httpx.Response]]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/health"
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        return answer()

    return httpx.Client(transport=httpx.MockTransport(handler))


def _json(body: dict[str, object], status: int = 200) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(status, json=body)


def _refused() -> httpx.Response:
    raise httpx.ConnectError("connection refused")


def test_wait_polls_until_the_new_commit_answers() -> None:
    clock = Clock()
    client = _client([_json(_body(commit="0ld0ld0")), _refused, _json(_body())])

    problem = wait(
        "https://api.test", COMMIT, 300, client, clock.sleep, clock.monotonic
    )

    assert problem is None
    assert clock.now == 20


def test_wait_times_out_with_the_last_problem() -> None:
    clock = Clock()
    client = _client([_json(_body(status="degraded", storage="error"))])

    problem = wait("https://api.test", COMMIT, 60, client, clock.sleep, clock.monotonic)

    assert problem is not None
    assert "storage" in problem
    assert 60 <= clock.now <= 70


def test_wait_reports_an_http_error() -> None:
    clock = Clock()
    client = _client([_json({"detail": "bad gateway"}, status=502)])

    problem = wait("https://api.test", COMMIT, 30, client, clock.sleep, clock.monotonic)

    assert problem is not None
    assert "502" in problem


def test_wait_reports_no_answer() -> None:
    clock = Clock()

    problem = wait(
        "https://api.test",
        COMMIT,
        30,
        _client([_refused]),
        clock.sleep,
        clock.monotonic,
    )

    assert problem is not None
    assert "no answer" in problem


def test_main_exits_zero_when_healthy(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["https://api.test/", COMMIT], client=_client([_json(_body())]))

    assert code == 0
    assert COMMIT in capsys.readouterr().out


def test_main_exits_one_and_says_why(capsys: pytest.CaptureFixture[str]) -> None:
    clock = Clock()
    code = main(
        ["https://api.test", COMMIT, "--timeout", "20"],
        client=_client([_json(_body(database="error", status="degraded"))]),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert code == 1
    assert "database" in capsys.readouterr().err
