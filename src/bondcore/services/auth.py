"""Dashboard sign-in: password hashing, sessions and failed-login throttling.

Passwords are hashed with scrypt (Python standard library, N=2^17, r=8, p=1, 16-byte salt), the
OWASP minimum for scrypt. A sign-in creates a random session token; the client keeps the token
and the database keeps only its SHA-256, so a database leak does not reveal live sessions.

Failed sign-ins are counted from ``audit_events`` (action ``auth.login_failed``), not from process
memory, so the limit holds across API workers and restarts.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from bondcore.config import get_settings
from bondcore.db import models as m

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**17, 8, 1
_MAXMEM = 256 * 1024 * 1024
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 256


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")


def hash_password(password: str) -> str:
    check_password_policy(password)
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=_MAXMEM, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(dk)}"


# verified against when the username does not exist, so the response time does not reveal it
_DUMMY_HASH = f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(b'0' * 16)}${_b64(b'0' * 32)}"


def verify_password(password: str, stored: str | None) -> bool:
    candidate = stored or _DUMMY_HASH
    try:
        scheme, n, r, p, salt, dk = candidate.split("$")
        if scheme != "scrypt":
            return False
        expected = _unb64(dk)
        got = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r),
                             p=int(p), maxmem=_MAXMEM, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected) and stored is not None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _user_key(username: str) -> str:
    return username.strip().lower()[:60]


# --- failed-login throttling ------------------------------------------------------------------

def login_retry_after(db: Session, username: str, client_ip: str | None, now: datetime | None = None) -> int | None:
    """Seconds until another attempt is allowed, or None if the attempt may proceed."""
    s = get_settings()
    now = now or now_utc()
    window = timedelta(seconds=s.login_failure_window_s)
    start = now - window
    key = _user_key(username)
    last_ok = db.scalar(select(func.max(m.AuditEvent.ts)).where(
        m.AuditEvent.action == "auth.login", m.AuditEvent.entity_id == key))
    since = max(start, _aware(last_ok)) if last_ok else start
    checks = [(m.AuditEvent.entity_id == key, since, s.login_max_failures_per_user)]
    if client_ip:
        checks.append((m.AuditEvent.client_ip == client_ip, start, s.login_max_failures_per_ip))
    wait = 0.0
    for cond, after, limit in checks:
        times = db.scalars(select(m.AuditEvent.ts).where(
            m.AuditEvent.action == "auth.login_failed", cond, m.AuditEvent.ts > after)
            .order_by(m.AuditEvent.ts.desc()).limit(limit)).all()
        if len(times) >= limit:
            # the oldest of the last `limit` failures must leave the window before another try
            wait = max(wait, (_aware(times[-1]) + window - now).total_seconds())
    return max(1, math.ceil(wait)) if wait > 0 else None


def record_failed_login(db: Session, username: str, client_ip: str | None, reason: str) -> None:
    db.add(m.AuditEvent(actor=_user_key(username) or "-", action="auth.login_failed", entity_type="user",
                        entity_id=_user_key(username), outcome="FAILED", client_ip=client_ip, details={"reason": reason}))


# --- sessions ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class NewSession:
    token: str
    row: m.UserSession


def find_login_user(db: Session, username: str) -> m.User | None:
    return db.scalar(select(m.User).where(func.lower(m.User.username) == _user_key(username)))


def create_session(db: Session, user: m.User, client_ip: str | None, user_agent: str | None) -> NewSession:
    s = get_settings()
    now = now_utc()
    token = secrets.token_urlsafe(32)
    row = m.UserSession(token_hash=hash_token(token), user_id=user.id, created_at=now, last_seen_at=now,
                        expires_at=now + timedelta(seconds=s.session_ttl_s), client_ip=client_ip,
                        user_agent=(user_agent or "")[:200] or None)
    db.add(row)
    user.last_login_at = now
    db.add(m.AuditEvent(actor=user.username, action="auth.login", entity_type="user", entity_id=_user_key(user.username),
                        outcome="SUCCESS", client_ip=client_ip, details={"role": user.role.value}))
    # opportunistic clean-up: sessions that ended more than a day ago
    cutoff = now - timedelta(days=1)
    for old in db.scalars(select(m.UserSession).where(m.UserSession.user_id == user.id,
                                                      m.UserSession.expires_at < cutoff)).all():
        db.delete(old)
    db.flush()
    return NewSession(token, row)


class SessionInvalid(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


TOUCH_INTERVAL = timedelta(seconds=60)


def resolve_session(db: Session, token: str) -> m.UserSession:
    """The live session for a token, refreshing its idle timer. Raises SessionInvalid."""
    s = get_settings()
    row = db.scalar(select(m.UserSession).where(m.UserSession.token_hash == hash_token(token)))
    if row is None or row.revoked_at is not None:
        raise SessionInvalid("invalid_session", "Session not recognised or signed out")
    now = now_utc()
    if now >= _aware(row.expires_at):
        raise SessionInvalid("session_expired", "Session expired; sign in again")
    if now - _aware(row.last_seen_at) >= timedelta(seconds=s.session_idle_s):
        raise SessionInvalid("session_expired", "Session expired after inactivity; sign in again")
    if not row.user.active:
        raise SessionInvalid("invalid_session", "Account disabled")
    if now - _aware(row.last_seen_at) >= TOUCH_INTERVAL:
        row.last_seen_at = now
    return row


def revoke_session(db: Session, row: m.UserSession, actor: str, client_ip: str | None) -> None:
    if row.revoked_at is None:
        row.revoked_at = now_utc()
    db.add(m.AuditEvent(actor=actor, action="auth.logout", entity_type="user", entity_id=_user_key(row.user.username),
                        outcome="SUCCESS", client_ip=client_ip, details={}))


def revoke_user_sessions(db: Session, user: m.User) -> int:
    now = now_utc()
    rows = db.scalars(select(m.UserSession).where(m.UserSession.user_id == user.id, m.UserSession.revoked_at.is_(None))).all()
    for r in rows:
        r.revoked_at = now
    return len(rows)
