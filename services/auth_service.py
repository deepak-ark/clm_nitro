# services/auth_service.py
import base64
import hashlib
import hmac
from fastapi import Request, HTTPException, Header
from config import SF_API_KEY
from typing import Optional

from config import SF_API_KEY
from services.db_mysql import (
    DB_ENABLED,
    fetch_user_by_username,
    insert_user,
    update_user_password_hash,  # NEW
)

# NOTE:
# We keep PBKDF2 verification only for backward compatibility so existing users can still login.
# After a successful PBKDF2 login, we auto-upgrade their stored hash to MD5.


def _md5_hex(password: str) -> str:
    return hashlib.md5((password or "").encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    """
    NEW: Store passwords as MD5 hex (32 chars) in users.password_hash
    """
    return _md5_hex(password)


def _verify_pbkdf2_sha256(password: str, stored: str) -> bool:
    """
    Backward-compatible verifier for the old format:
    pbkdf2_sha256$<iters>$<salt_b64>$<dk_b64>
    """
    try:
        kind, iters_s, salt_b64, dk_b64 = stored.split("$", 3)
        if kind != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        salt = base64.b64decode(salt_b64.encode("ascii"))
        dk_expected = base64.b64decode(dk_b64.encode("ascii"))

        dk = hashlib.pbkdf2_hmac(
            "sha256", (password or "").encode("utf-8"), salt, iters
        )
        dk = hashlib.pbkdf2_hmac(
            "sha256", (password or "").encode("utf-8"), salt, iters
        )
        return hmac.compare_digest(dk, dk_expected)
    except Exception:
        return False


def verify_password(password: str, stored: str) -> bool:
    """
    Supports:
    - Old PBKDF2 format (pbkdf2_sha256$...)
    - New MD5 format:
        - either plain 32-char hex
        - or "md5$<hex>" (also supported if you ever store like that)
    """
    if not stored:
        return False

    stored = (stored or "").strip()

    # Old PBKDF2 support (so existing users can still login once)
    if stored.startswith("pbkdf2_sha256$"):
        return _verify_pbkdf2_sha256(password, stored)

    # Optional prefixed md5$ format
    if stored.lower().startswith("md5$"):
        stored = stored.split("$", 1)[1].strip()

    # Treat as plain MD5 hex
    candidate = _md5_hex(password).lower()
    return hmac.compare_digest(candidate, stored.lower())


def authenticate(username: str, password: str):
    username = (username or "").strip()
    password = password or ""
    if not username:
        return None

    if not DB_ENABLED:
        return None

    u = fetch_user_by_username(username)
    if not u:
        return None
    if int(u.get("is_active") or 0) != 1:
        return None

    stored_hash = (u.get("password_hash") or "").strip()
    if not verify_password(password, stored_hash):
        return None

    # If user had old PBKDF2 hash, upgrade to MD5 on successful login
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            update_user_password_hash(int(u["id"]), hash_password(password))
        except Exception:
            # Don't block login if upgrade fails
            pass

    return {"id": u["id"], "username": u["username"], "role": u["role"]}


def require_login(request: Request):
    user = request.session.get("user")
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


def require_superadmin(request: Request):
    user = require_login(request)
    if user.get("role") != "superadmin":
        raise HTTPException(status_code=403, detail="Forbidden")
    return user


def bootstrap_superadmin_if_needed():
    """
    Ensures a superadmin exists:
      username: superadmin
      password: admin@123
    """
    if not DB_ENABLED:
        return

    existing = fetch_user_by_username("superadmin")
    if existing:
        return

    phash = hash_password("admin@123")  # now MD5
    uid = insert_user("superadmin", phash, role="superadmin", is_active=1)
    if uid:
        print(
            "[AUTH] Bootstrapped superadmin (username=superadmin, password=admin@123)"
        )


# ---------------------------------------------------------------------------
# Salesforce API Key Auth
# ---------------------------------------------------------------------------


def require_sf_api_key(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    """
    FastAPI dependency: validates the X-API-Key header for Salesforce webhook endpoints.
    Set SF_API_KEY in .env to the shared secret.
    """
    if not SF_API_KEY:
        raise HTTPException(
            status_code=500, detail="SF_API_KEY is not configured on the server"
        )
    if not x_api_key:
        raise HTTPException(status_code=401, detail="X-API-Key header is required")
    if not hmac.compare_digest(x_api_key.strip(), SF_API_KEY):
        raise HTTPException(status_code=401, detail="Invalid API key")
        print(
            "[AUTH] Bootstrapped superadmin (username=superadmin, password=admin@123)"
        )


# ---------------------------------------------------------------------------
# Salesforce API Key Auth
# ---------------------------------------------------------------------------


def require_sf_api_key(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    """
    FastAPI dependency: validates the X-API-Key header for Salesforce webhook endpoints.
    Set SF_API_KEY in .env to the shared secret.
    """
    if not SF_API_KEY:
        raise HTTPException(
            status_code=500, detail="SF_API_KEY is not configured on the server"
        )
    if not x_api_key:
        raise HTTPException(status_code=401, detail="X-API-Key header is required")
    if not hmac.compare_digest(x_api_key.strip(), SF_API_KEY):
        raise HTTPException(status_code=401, detail="Invalid API key")
