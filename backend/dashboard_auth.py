import base64
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta
from getpass import getpass
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from models import DashboardSession


SESSION_COOKIE = "dashboard_session"
SESSION_HOURS = 12
PASSWORD_ITERATIONS = 310_000
PASSWORD_HASH_ENV = "DASHBOARD_PASSWORD_HASH"


def password_hash(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Dashboard password must be at least 12 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ITERATIONS)
    return "$".join(
        (
            "pbkdf2_sha256",
            str(PASSWORD_ITERATIONS),
            base64.urlsafe_b64encode(salt).decode(),
            base64.urlsafe_b64encode(digest).decode(),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds, salt_text, digest_text = encoded.split("$", 3)
        iterations = int(rounds)
        if algorithm != "pbkdf2_sha256" or not 100_000 <= iterations <= 1_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def is_configured() -> bool:
    return bool(os.getenv("DASHBOARD_USERNAME") and os.getenv(PASSWORD_HASH_ENV))


def require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if not origin or not host or urlsplit(origin).netloc.casefold() != host.casefold():
        raise HTTPException(status_code=403, detail="A same-origin request is required")


def require_dashboard_session(request: Request, db: Session) -> DashboardSession:
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        require_same_origin(request)

    raw_token = request.cookies.get(SESSION_COOKIE)
    if not raw_token:
        raise HTTPException(status_code=401, detail="Authentication required")

    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    session = db.query(DashboardSession).filter(
        DashboardSession.token_hash == token_hash
    ).first()
    if not session:
        raise HTTPException(status_code=401, detail="Authentication required")

    expires_at = session.expires_at
    if expires_at.tzinfo is not None:
        expires_at = expires_at.replace(tzinfo=None)
    if expires_at <= datetime.utcnow():
        db.delete(session)
        db.commit()
        raise HTTPException(status_code=401, detail="Session expired")
    return session


if __name__ == "__main__":
    first = getpass("New dashboard password (minimum 12 characters): ")
    second = getpass("Confirm dashboard password: ")
    if first != second:
        raise SystemExit("Passwords did not match.")
    print(password_hash(first))
