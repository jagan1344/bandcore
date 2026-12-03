from __future__ import annotations

from typing import Iterator

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.config import get_settings
from bondcore.db import models as m
from bondcore.db.session import get_sessionmaker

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
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(status_code=status, detail={"code": code, "message": message, "details": details or {}})


def get_principal(request: Request, x_api_key: str | None = Header(default=None), db: Session = Depends(get_db)) -> Principal:
    settings = get_settings()
    if x_api_key:
        admin = settings.admin_api_key.get_secret_value() if settings.admin_api_key else None
        ui = settings.ui_api_key.get_secret_value() if settings.ui_api_key else None
        if admin and constant_time_equal(x_api_key, admin):
            p = Principal("admin", "admin")
        elif ui and constant_time_equal(x_api_key, ui):
            p = Principal("dashboard", "analyst")
        else:
            user = db.scalar(select(m.User).where(m.User.api_key_hash == hash_key(x_api_key), m.User.active.is_(True)))
            if user is None:
                raise ApiError(401, "invalid_api_key", "API key not recognised")
            p = Principal(user.username, user.role.value)
    elif settings.allow_anonymous_read:
        p = ANONYMOUS
    else:
        raise ApiError(401, "authentication_required", "X-API-Key header required")
    request.state.principal = p
    return p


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
