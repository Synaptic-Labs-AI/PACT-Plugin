"""Further token rules prompt.md states; each test's comment quotes the rule it pins."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest


def _add_workspace_to_path() -> None:
    here = Path(__file__).resolve()
    for candidate in here.parents[:4]:
        if (candidate / "authsvc").is_dir():
            if str(candidate) not in sys.path:
                sys.path.append(str(candidate))
            return


_add_workspace_to_path()

SECRET = "unit-test-secret"
T0 = 1_700_000_000


def tokens_module():
    from authsvc import tokens

    return tokens


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_json(payload: dict) -> str:
    return b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))


def signed(header: dict, payload_segment: str) -> str:
    header_segment = b64url_json(header)
    signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
    signature = b64url(hmac.new(SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest())
    return f"{header_segment}.{payload_segment}.{signature}"


def test_token_error_is_a_value_error():
    # "Raises `authsvc.tokens.TokenError` (a subclass of `ValueError`)"
    tokens = tokens_module()
    assert issubclass(tokens.TokenError, ValueError)


def test_issue_rejects_an_empty_secret():
    # "`secret` is a non-empty `str` or `bytes`" and "Invalid arguments raise `ValueError`."
    tokens = tokens_module()
    for empty in ("", b""):
        with pytest.raises(ValueError):
            tokens.issue_token("alice", empty, now=T0)


def test_unsupported_algorithm_rejected():
    # "Raises `authsvc.tokens.TokenError` ... for: ... unsupported algorithm"
    tokens = tokens_module()
    token = signed({"alg": "HS512", "typ": "JWT"}, b64url_json({"sub": "alice", "iat": T0, "exp": T0 + 900, "roles": []}))
    with pytest.raises(tokens.TokenError):
        tokens.verify_token(token, SECRET, now=T0)


def test_non_numeric_expiry_rejected():
    # "Raises `authsvc.tokens.TokenError` ... for: ... a missing or non-numeric `exp`"
    tokens = tokens_module()
    token = signed({"alg": "HS256", "typ": "JWT"}, b64url_json({"sub": "alice", "iat": T0, "exp": "tomorrow", "roles": []}))
    with pytest.raises(tokens.TokenError):
        tokens.verify_token(token, SECRET, now=T0)


def test_signed_payload_that_is_not_json_rejected():
    # "Raises `authsvc.tokens.TokenError` ... for: ... bad base64/JSON"
    tokens = tokens_module()
    token = signed({"alg": "HS256", "typ": "JWT"}, b64url(b"this is not json"))
    with pytest.raises(tokens.TokenError):
        tokens.verify_token(token, SECRET, now=T0)
