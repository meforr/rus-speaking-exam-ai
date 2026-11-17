"""Пароли новых аккаунтов и совместимость с существующими хешами."""
import hashlib
import hmac
import secrets

from backend.app.core.config import settings

ITERATIONS = 600_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if stored.startswith("pbkdf2_sha256$"):
        try:
            _, rounds, salt, expected = stored.split("$")
            digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(rounds))
            return hmac.compare_digest(digest.hex(), expected)
        except (ValueError, TypeError):
            return False
    legacy = hashlib.sha256(f"{settings.jwt_secret_key}:{password}".encode()).hexdigest()
    return hmac.compare_digest(legacy, stored)
