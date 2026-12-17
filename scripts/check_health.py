"""Waits until a deployed backend reports ok and the commit just deployed (spec 027).

uv run python scripts/check_health.py https://api.example.org <commit> [--timeout 300]

The platform keeps the previous deployment answering until the new one is up, so a
plain "ok" is not enough: the check waits for the new commit. It prints only the health
fields, never the response headers or anything secret.
"""

import argparse
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx

INTERVAL_SECONDS = 10
DEPENDENCIES = ("database", "llm", "storage")


def verdict(body: dict[str, Any], commit: str) -> str | None:
    """None when the body is a healthy answer from the commit; otherwise what is not."""
    if "status" not in body:
        return "the answer is not a health report"
    failing = [name for name in DEPENDENCIES if body.get(name) != "ok"]
    problems = [f"{name} is not ok" for name in failing]
    if body.get("status") != "ok" and not failing:
        problems.append(f"status is {body.get('status')}")
    if body.get("commit") != commit:
        problems.append(f"commit is {body.get('commit')}, expected {commit}")
    return "; ".join(problems) or None


def _probe(url: str, commit: str, client: httpx.Client) -> str | None:
    try:
        response = client.get(url, timeout=10)
    except httpx.HTTPError as error:
        return f"no answer from {url} ({type(error).__name__})"
    if response.status_code != 200:
        return f"HTTP {response.status_code} from {url}"
    try:
        body = response.json()
    except ValueError:
        return "the answer is not JSON"
    return verdict(body, commit) if isinstance(body, dict) else "unexpected answer"


def wait(
    base_url: str,
    commit: str,
    timeout: float,
    client: httpx.Client,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> str | None:
    """Polls health until it passes (None) or the timeout ends (the last problem)."""
    url = f"{base_url.rstrip('/')}/v1/health"
    start = monotonic()
    while True:
        problem = _probe(url, commit, client)
        if problem is None or monotonic() - start >= timeout:
            return problem
        sleep(INTERVAL_SECONDS)


def main(
    argv: list[str] | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    parser = argparse.ArgumentParser(
        description="Waits until a deployed backend reports ok and its commit."
    )
    parser.add_argument("base_url")
    parser.add_argument("commit")
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args(argv)

    with client or httpx.Client() as http:
        problem = wait(args.base_url, args.commit, args.timeout, http, sleep, monotonic)
    if problem is not None:
        print(f"Health check failed: {problem}", file=sys.stderr)
        return 1
    print(f"Healthy on commit {args.commit}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
