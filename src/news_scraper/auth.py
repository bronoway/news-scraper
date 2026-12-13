"""Password verification, server-side sessions and login throttling."""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.security import APIKeyCookie
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from news_scraper.db.models import AuthSession, User, utcnow
from news_scraper.settings import Settings

COOKIE_NAME = "news_session"
session_cookie = APIKeyCookie(name=COOKIE_NAME, auto_error=False)
ROLES = ("admin", "viewer")
password_hasher = PasswordHash.recommended()


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128, repr=False)


def validate_auth_settings(settings: Settings) -> None:
    origin = settings.auth_origin
    try:
        parts = urlsplit(origin)
        port = parts.port
    except ValueError:
        raise ValueError("NEWS_AUTH_ORIGIN must be a valid origin") from None
    if (not parts.hostname or parts.username or parts.password or parts.path or parts.query or parts.fragment
            or origin != f"{parts.scheme}://{parts.netloc}" or port == 0):
        raise ValueError("Set NEWS_AUTH_ORIGIN to the exact application origin, without a trailing slash")
    if settings.auth_cookie_secure:
        if parts.scheme != "https":
            raise ValueError("Secure session cookies require an HTTPS NEWS_AUTH_ORIGIN")
    elif parts.scheme != "http" or parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Insecure session cookies are allowed only for loopback HTTP development")


def normalize_username(username: str) -> str:
    username = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,63}", username):
        raise ValueError("Username must be 3–64 characters using letters, digits, dots, underscores or hyphens")
    return username


def hash_password(password: str) -> str:
    if not 15 <= len(password) <= 128:
        raise ValueError("Password must be 15–128 characters")
    return password_hasher.hash(password)


def create_user(engine: Engine, username: str, password: str, role: str) -> None:
    username = normalize_username(username)
    if role not in ROLES:
        raise ValueError("Invalid role")
    with Session(engine) as session:
        if session.exec(select(User).where(User.username == username)).first():
            raise ValueError("Username already exists")
        session.add(User(username=username, password_hash=hash_password(password), role=role))
        session.commit()


def reset_password(engine: Engine, username: str, password: str) -> None:
    username = normalize_username(username)
    with Session(engine) as session:
        user = session.exec(select(User).where(User.username == username)).first()
        if user is None:
            raise ValueError("Unknown username")
        user.password_hash, user.updated_at = hash_password(password), utcnow()
        session.add(user)
        session.exec(delete(AuthSession).where(AuthSession.user_id == user.id))
        session.commit()


def token_hash(token: str | None) -> str | None:
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class LoginLimiter:
    """Bounded fixed-window login quotas for the single API worker."""

    window = 300
    max_buckets = 4096

    def __init__(self):
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], tuple[int, float]] = {}

    def check(self, ip: str, username: str) -> None:
        now = time.monotonic()
        quotas = [(("ip", ip), 20), (("account", username), 5)]
        with self._lock:
            self._buckets = {key: value for key, value in self._buckets.items() if value[1] > now}
            for key, limit in quotas:
                count, expires = self._buckets.get(key, (0, now + self.window))
                if count >= limit:
                    raise HTTPException(429, "Too many login attempts",
                                        headers={"Retry-After": str(max(1, int(expires - now + 1)))})
            missing = sum(key not in self._buckets for key, _ in quotas)
            if len(self._buckets) + missing > self.max_buckets:
                raise HTTPException(429, "Too many login attempts", headers={"Retry-After": str(self.window)})
            for key, _ in quotas:
                count, expires = self._buckets.get(key, (0, now + self.window))
                self._buckets[key] = (count + 1, expires)


class Auth:
    def __init__(self, engine: Engine, settings: Settings):
        validate_auth_settings(settings)
        self.engine = engine
        self.settings = settings
        self.limiter = LoginLimiter()
        self._dummy_hash = password_hasher.hash(secrets.token_urlsafe(32))

    def check_origin(self, request: Request) -> None:
        if request.headers.getlist("origin") != [self.settings.auth_origin]:
            raise HTTPException(403, "Invalid request origin")

    def login(self, credentials: LoginRequest, request: Request) -> tuple[str, User]:
        # Normalize even unknown names so the same account cannot bypass throttling by changing case.
        username = credentials.username.strip().lower()
        self.limiter.check(request.client.host if request.client else "unknown", username)
        with Session(self.engine) as session:
            user = session.exec(select(User).where(User.username == username)).first()
            try:
                valid = password_hasher.verify(credentials.password, user.password_hash if user else self._dummy_hash)
            except UnknownHashError:
                valid = False
            if not valid or user is None or not user.is_active or user.role not in ROLES:
                raise HTTPException(401, "Invalid username or password")
            token = secrets.token_urlsafe(32)
            now = int(time.time())
            session.exec(delete(AuthSession).where(AuthSession.expires_at <= now))
            previous = token_hash(request.cookies.get(COOKIE_NAME))
            if previous:
                session.exec(delete(AuthSession).where(AuthSession.token_hash == previous))
            session.add(AuthSession(token_hash=token_hash(token), user_id=user.id, created_at=now,
                                    expires_at=now + self.settings.auth_session_ttl_seconds))
            session.commit()
            session.refresh(user)
            return token, user

    def user_for_token(self, token: str | None) -> User | None:
        digest = token_hash(token)
        if not digest:
            return None
        with Session(self.engine) as session:
            stored = session.get(AuthSession, digest)
            if stored is None or stored.expires_at <= int(time.time()):
                return None
            user = session.get(User, stored.user_id)
            return user if user and user.is_active and user.role in ROLES else None

    def revoke(self, token: str | None) -> None:
        digest = token_hash(token)
        if digest:
            with Session(self.engine) as session:
                session.exec(delete(AuthSession).where(AuthSession.token_hash == digest))
                session.commit()
