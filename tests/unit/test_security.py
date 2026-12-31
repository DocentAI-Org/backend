import io
import time
import urllib.error
import uuid
from email.message import Message

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.security import _jwks_client, verify_token

SECRET = "unit-test-secret-with-enough-length-123"


def _settings() -> Settings:
    return Settings(supabase_jwt_secret=SECRET)


def _token(**overrides: object) -> str:
    now = int(time.time())
    claims = {
        "sub": str(uuid.uuid4()),
        "aud": "authenticated",
        "exp": now + 60,
        **overrides,
    }
    return jwt.encode(claims, SECRET, algorithm="HS256")


def test_valid_hs256_token_returns_subject() -> None:
    user_id = uuid.uuid4()

    assert verify_token(_token(sub=str(user_id)), _settings()) == user_id


@pytest.mark.parametrize(
    "token",
    [
        _token(exp=int(time.time()) - 5),
        _token(aud="anon"),
        _token(sub="not-a-uuid"),
        jwt.encode({"sub": str(uuid.uuid4()), "aud": "authenticated"}, SECRET, "HS256"),
        jwt.encode(
            {
                "sub": str(uuid.uuid4()),
                "aud": "authenticated",
                "exp": int(time.time()) + 60,
            },
            "another-secret-with-enough-length-12345",
            "HS256",
        ),
    ],
)
def test_invalid_tokens_are_rejected(token: str) -> None:
    with pytest.raises(ApiError) as error:
        verify_token(token, _settings())
    assert error.value.code == "unauthenticated"


def test_hs256_token_is_rejected_without_configured_secret() -> None:
    with pytest.raises(ApiError):
        verify_token(_token(), Settings(supabase_jwt_secret=None))


def _es256_token() -> str:
    return jwt.encode(
        {"sub": str(uuid.uuid4()), "aud": "authenticated", "exp": time.time() + 60},
        ec.generate_private_key(ec.SECP256R1()),
        "ES256",
        headers={"kid": "k1"},
    )


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.URLError("no route"),
        urllib.error.HTTPError("http://auth.test", 502, "Bad Gateway", Message(), None),
        TimeoutError(),
        ConnectionResetError(),
    ],
)
def test_a_session_is_not_refused_when_auth_cannot_be_reached(
    monkeypatch, failure
) -> None:
    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr("urllib.request.OpenerDirector.open", fail)
    _jwks_client.cache_clear()

    with pytest.raises(ApiError) as error:
        verify_token(_es256_token(), _settings())

    assert (error.value.status_code, error.value.code) == (503, "auth_unavailable")


@pytest.mark.parametrize(
    ("body", "status"),
    # A gateway's page is an outage; a key set without the token's key is not.
    [(b"<html>Maintenance</html>", 503), (b'{"keys": []}', 401)],
)
def test_an_answer_that_is_not_a_key_set(monkeypatch, body, status) -> None:
    monkeypatch.setattr(
        "urllib.request.OpenerDirector.open", lambda *_a, **_k: io.BytesIO(body)
    )
    _jwks_client.cache_clear()

    with pytest.raises(ApiError) as error:
        verify_token(_es256_token(), _settings())

    assert error.value.status_code == status
