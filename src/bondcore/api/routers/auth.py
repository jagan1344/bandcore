"""Dashboard sign-in. The Next.js server calls these on the user's behalf and keeps the session
token in an HttpOnly cookie; programmatic clients keep using X-API-Key."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from bondcore.config import get_settings
from bondcore.db import models as m
from bondcore.services import auth as svc

from ..deps import ApiError, client_ip, get_db, get_principal
from ..security import Principal

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=svc.MAX_PASSWORD_LENGTH)


def _user_out(name: str, role: str) -> dict:
    p = Principal(name, role)
    return {"name": name, "role": role, "permissions": sorted(p.permissions)}


@router.post("/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db, scope="function")):
    """Exchange a username and password for a session token. Failures get one generic message."""
    ip = client_ip(request)
    retry = svc.login_retry_after(db, body.username, ip)
    if retry:
        raise ApiError(429, "login_rate_limited", "Too many failed sign-in attempts. Try again later.",
                       {"retry_after_s": retry}, headers={"Retry-After": str(retry)})
    user = svc.find_login_user(db, body.username)
    ok = svc.verify_password(body.password, user.password_hash if user else None)  # constant work either way
    if not ok or user is None or not user.active:
        reason = "unknown_user" if user is None else ("inactive" if not user.active else "bad_password")
        if user is not None and user.password_hash is None:
            reason = "no_password"
        svc.record_failed_login(db, body.username, ip, reason)
        db.commit()  # keep the failure record although the request fails
        raise ApiError(401, "invalid_credentials", "Username or password is incorrect")
    new = svc.create_session(db, user, ip, request.headers.get("user-agent"))
    # commit before answering: FastAPI may finish the dependency (and its commit) after the response
    # is sent, and the browser uses the token immediately
    db.commit()
    s = get_settings()
    return {"token": new.token, "token_type": "bearer", "expires_at": new.row.expires_at.isoformat(),
            "idle_timeout_s": s.session_idle_s, "user": _user_out(user.username, user.role.value)}


@router.post("/logout")
def logout(request: Request, principal: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")):
    """End the calling session. The token stops working immediately."""
    if principal.session_id is None:
        raise ApiError(400, "not_a_session", "Only a signed-in session can sign out; API keys are revoked by an administrator")
    row = db.get(m.UserSession, principal.session_id)
    svc.revoke_session(db, row, principal.name, client_ip(request))
    db.commit()  # the token must be dead before the client is told it signed out
    return {"status": "signed_out"}


@router.get("/me")
def me(principal: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")):
    out = {**_user_out(principal.name, principal.role), "auth": principal.auth}
    if principal.session_id is not None:
        row = db.scalar(select(m.UserSession).where(m.UserSession.id == principal.session_id))
        out["session"] = {"expires_at": row.expires_at.isoformat(), "idle_timeout_s": get_settings().session_idle_s}
    return out
