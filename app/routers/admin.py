"""Admin pages. Every route here requires an active admin."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User, UserStatus
from app.security import end_all_sessions, require_admin
from app.templating import templates

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


@router.get("/users", response_class=HTMLResponse)
def list_users(request: Request, status: str = "", db: Session = Depends(get_db)):
    selected = UserStatus(status) if status in {s.value for s in UserStatus} else None
    # Accounts waiting for approval come first.
    query = select(User).order_by(
        case((User.status == UserStatus.PENDING, 0), else_=1), User.created_at.desc()
    )
    if selected:
        query = query.where(User.status == selected)
    pending_count = db.scalar(
        select(func.count()).select_from(User).where(User.status == UserStatus.PENDING)
    )
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {"users": db.scalars(query).all(), "selected": selected, "pending_count": pending_count},
    )


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    return user


@router.post("/users/{user_id}/approve")
def approve_user(user_id: int, db: Session = Depends(get_db)):
    """Approve a pending account or unblock a blocked one."""
    _get_user(db, user_id).status = UserStatus.ACTIVE
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/block")
def block_user(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    user = _get_user(db, user_id)
    # Since nobody can block themselves, at least one active admin always remains.
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="Kendi hesabınızı engelleyemezsiniz.")
    user.status = UserStatus.BLOCKED
    end_all_sessions(db, user.id)
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)
