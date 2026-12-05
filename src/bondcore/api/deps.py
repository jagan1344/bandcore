from __future__ import annotations

from typing import Iterator

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.config import get_settings
from bondcore.db import models as m
from bondcore.db.session import get_sessionmaker
from bondcore.services import auth as auth_service

from .security import ANONYMOUS, Principal, constant_time_equal, hash_key


def get_db() -> Iterator[Session]:
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


class ApiError(HTTPException):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None,
                 headers: dict[str, str] | None = None):
        super().__init__(status_code=status, detail={"code": code, "message": message, "details": details or {}},
                         headers=headers)


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "invalid_session", "Authorization header must be 'Bearer <session token>'")
    return token.strip()


def get_principal(request: Request, x_api_key: str | None = Header(default=None),
                  authorization: str | None = Header(default=None), db: Session = Depends(get_db, scope="function")) -> Principal:
    """Who is calling. Dashboard users send a session token (``Authorization: Bearer``), programmatic
    clients an API key (``X-API-Key``). Anonymous read access only if BONDCORE_ALLOW_ANONYMOUS_READ=true."""
    settings = get_settings()
    token = bearer_token(authorization)
    if token:
        try:
            sess = auth_service.resolve_session(db, token)
        except auth_service.SessionInvalid as exc:
            raise ApiError(401, exc.code, str(exc)) from None
        p = Principal(sess.user.username, sess.user.role.value, auth="session", session_id=sess.id)
    elif x_api_key:
        admin = settings.admin_api_key.get_secret_value() if settings.admin_api_key else None
        if admin and constant_time_equal(x_api_key, admin):
            p = Principal("admin", "admin")
        else:
            user = db.scalar(select(m.User).where(m.User.api_key_hash == hash_key(x_api_key), m.User.active.is_(True)))
            if user is None:
                raise ApiError(401, "invalid_api_key", "API key not recognised")
            p = Principal(user.username, user.role.value)
    elif settings.allow_anonymous_read:
        p = ANONYMOUS
    else:
        raise ApiError(401, "authentication_required", "Sign in, or send an X-API-Key header")
    request.state.principal = p
    return p


def client_ip(request: Request) -> str | None:
    """Client address as seen by uvicorn (which applies X-Forwarded-For only from trusted proxies)."""
    return request.client.host[:64] if request.client else None


def require(permission: str):
    def dep(principal: Principal = Depends(get_principal)) -> Principal:
        if not principal.can(permission):
            raise ApiError(403, "forbidden", f"'{principal.role}' role lacks permission '{permission}'")
        return principal

    return dep


def paginate(page: int, size: int) -> tuple[int, int]:
    if page < 1:
        raise ApiError(422, "invalid_pagination", "page must be >= 1")
    if not 1 <= size <= 500:
        raise ApiError(422, "invalid_pagination", "size must be between 1 and 500")
    return (page - 1) * size, size
