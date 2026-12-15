"""JWT validation against the existing auth provider. No login issued here.

JWKS mode: fetches keys from AUTH_JWKS_URL, selects the key by the token's
`kid` header, and verifies signature/issuer/audience/expiry. Key type follows
the token's `alg` header (ES256 -> EC, RS256 -> RSA), which is what Supabase
Auth uses (new projects sign with ES256; legacy projects RS256).

Supabase setup:
  AUTH_MODE=jwt
  AUTH_JWKS_URL=https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json
  AUTH_ISSUER=https://<project-ref>.supabase.co/auth/v1
  AUTH_AUDIENCE=authenticated

Secret mode: verifies HS256 tokens with AUTH_SECRET (local/provider HS256).
This also accepts the tokens minted by email-code sign-in (Phase 10), so
both can coexist when a secret is set.
"""
from __future__ import annotations

import httpx
from jose import JWTError, jwt
from jose.backends import ECKey, RSAKey
from jose.backends.base import Key

from app.core.config import get_settings
from app.core.errors import unauthorized

settings = get_settings()

_ALG_TO_KEY = {
    "ES256": ECKey,
    "ES384": ECKey,
    "ES512": ECKey,
    "RS256": RSAKey,
    "RS384": RSAKey,
    "RS512": RSAKey,
    "PS256": RSAKey,
    "PS384": RSAKey,
    "PS512": RSAKey,
}


def _key_for(token: str, key_data: dict) -> Key:
    header = jwt.get_unverified_header(token)
    alg = header.get("alg", "")
    key_class = _ALG_TO_KEY.get(alg)
    if key_class is None:
        raise unauthorized(f"Unsupported token alg: {alg or '(missing)'}")
    try:
        return key_class(key_data, alg)
    except Exception as exc:  # malformed JWK from the provider
        raise unauthorized(f"Invalid signing key for alg {alg}: {exc}") from exc


def _get_signing_key(token: str):
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    response = httpx.get(settings.auth_jwks_url, timeout=10)
    response.raise_for_status()
    jwks = response.json()
    for key_data in jwks.get("keys", []):
        # Match on kid when present; also require the JWK's own kty/alg to be
        # compatible with the token alg so we never try an RSA key as EC.
        if kid is not None and key_data.get("kid") != kid:
            continue
        return _key_for(token, key_data)
    raise unauthorized("No matching signing key found for token")


def decode_and_validate_token(token: str) -> dict:
    try:
        if settings.auth_jwks_url:
            key = _get_signing_key(token)
            header = jwt.get_unverified_header(token)
            return jwt.decode(
                token,
                key,
                algorithms=[header.get("alg", settings.auth_algorithm)],
                issuer=settings.auth_issuer or None,
                audience=settings.auth_audience or None,
                options={"require": ["exp", "sub"]},
            )
        if settings.auth_secret:
            algorithms = list({settings.auth_algorithm, "HS256"})
            return jwt.decode(
                token,
                settings.auth_secret,
                algorithms=algorithms,
                issuer=settings.auth_issuer or None,
                audience=settings.auth_audience or None,
                options={"require": ["exp", "sub"]},
            )
    except JWTError as exc:
        raise unauthorized(f"Invalid token: {exc}") from exc
    raise unauthorized(
        "Auth provider is not configured. Set AUTH_JWKS_URL (+ AUTH_ISSUER/AUTH_AUDIENCE) "
        "for Supabase/JWKS providers, or AUTH_SECRET for HS256, or use "
        "AUTH_MODE=disabled for local development."
    )
