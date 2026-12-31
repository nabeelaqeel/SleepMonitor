"""Shared config for the auth API.

Loads .env.development on import and exposes the DSN + JWT secret — import
order safe, so every module that needs these values just imports from here.

WORKDIR NOTE: uvicorn must be started from the repository root so the
relative .env.development path resolves (same as the ingest worker).
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv(".env.development")

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://sleep_user:changeme@localhost:5432/sleep_monitor",
)

# Tokens are signed with this secret — a committed fallback would let anyone
# forge valid JWTs, so startup refuses missing or weak values, plus the exact
# committed placeholders (a copied .env.example must never boot as a signing
# key). Strong operator secrets are always accepted, even ones that merely
# contain the word "change_me".
_JWT_SECRET_PLACEHOLDERS = {
    "change_me_random_hex_at_least_32_characters_long",  # current .env.example
    "change_me_random_hex",                              # pre-hardening template
}
JWT_SECRET = os.getenv("JWT_SECRET", "").strip()
if len(JWT_SECRET) < 32 or JWT_SECRET.lower() in _JWT_SECRET_PLACEHOLDERS:
    raise RuntimeError(
        "JWT_SECRET is missing, too weak (needs >= 32 characters), or is still "
        "a placeholder from .env.example. "
        'Generate one with: python3 -c "import secrets; print(secrets.token_hex(32));" '
        "and write the value to .env.development"
    )

# Shared secret for per-account MQTT credential derivation (api/mqtt_auth.py).
# Empty keeps the local anonymous dev broker usable without credentials.
MQTT_AUTH_SECRET = os.getenv("MQTT_AUTH_SECRET", "").strip()

# Fernet key (urlsafe-base64 32 bytes) encrypting per-patient Garmin API
# keys at rest (garmin_keys.api_key_enc). Empty disables /garmin/* with 503.
GARMIN_KEY_ENC_KEY = os.getenv("GARMIN_KEY_ENC_KEY", "").strip()

# Demo account seeding can be turned off for anything beyond the demo
# deployment (set SEED_DEMO_USERS=false); production users should be
# provisioned separately with a hash from api.security.hash_password.
DEMO_SEEDING_ENABLED = os.getenv("SEED_DEMO_USERS", "true").strip().lower() in (
    "1", "true", "yes",
)

# Public HTTPS base returned by the watch pairing claim endpoint; empty falls
# back to the incoming request's origin (staging tunnel or production domain).
CIQ_PUBLIC_BASE_URL = os.getenv("CIQ_PUBLIC_BASE_URL", "").strip().rstrip("/")

# Google sign-in is opt-in: unset keeps the LAN demo fully offline —
# /auth/google then answers 503 instead of ever touching Google's servers.
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
