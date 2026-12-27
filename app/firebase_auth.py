from __future__ import annotations

from typing import Any

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientError, PyJWTError

from app.config import FIREBASE_PROJECT_ID

# Google's public signing certificates are cached locally. No Firebase service
# account or private secret is needed for this authentication-only integration.
_jwks_client = PyJWKClient(
    f"https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com",
    cache_keys=True,
    max_cached_keys=8,
    lifespan=3600,
    timeout=10,
)


class FirebaseTokenError(ValueError):
    """Raised when Firebase cannot authenticate a Google user."""


def verify_google_firebase_token(id_token: str) -> dict[str, Any]:
    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(id_token).key
        payload = jwt.decode(
            id_token,
            signing_key,
            algorithms=["RS256"],
            audience=FIREBASE_PROJECT_ID,
            issuer=f"https://securetoken.google.com/{FIREBASE_PROJECT_ID}",
            leeway=60,
            options={"require": ["exp", "iat", "sub", "email"]},
        )
    except (PyJWTError, PyJWKClientError, OSError, ValueError) as exc:
        raise FirebaseTokenError("We could not verify your Google sign-in. Please try again.") from exc

    firebase = payload.get("firebase") or {}
    if firebase.get("sign_in_provider") != "google.com":
        raise FirebaseTokenError("Only Google sign-in is enabled.")
    email = str(payload.get("email", "")).strip().lower()
    if not email or not payload.get("email_verified"):
        raise FirebaseTokenError("Your Google account must have a verified email address.")
    firebase_uid = str(payload.get("sub", "")).strip()
    if not firebase_uid:
        raise FirebaseTokenError("The Firebase token is missing its user ID.")
    return {
        "firebase_uid": firebase_uid,
        "email": email,
        "display_name": str(payload.get("name") or email.split("@", 1)[0])[:150],
        "photo_url": str(payload.get("picture") or "")[:1500],
    }
