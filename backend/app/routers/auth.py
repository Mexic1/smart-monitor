import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.context import AppContext, get_ctx
from app.db import get_session
from app.models import User
from app.security import check_login, hash_password, validate_new_password

router = APIRouter()

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def flash(request: Request, message: str, category: str = "error") -> None:
    request.session.setdefault("_flash", []).append([category, message])


def _back(tab: str = "signin") -> RedirectResponse:
    return RedirectResponse(f"/login?tab={tab}", status_code=303)


@router.post("/signin")
def signin(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    session: Session = Depends(get_session),
):
    user = check_login(session, email.strip(), password)
    if user is None:
        flash(request, "Wrong email or password.")
        return _back()
    request.session.clear()  # prevent session fixation
    request.session["uid"] = user.id
    return RedirectResponse("/", status_code=303)


@router.post("/signup")
def signup(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    password_repeat: str = Form(...),
    session: Session = Depends(get_session),
    ctx: AppContext = Depends(get_ctx),
):
    if not ctx.settings.allow_signup:
        flash(request, "Creating new accounts is disabled.")
        return _back()
    email = email.strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        flash(request, "Invalid email address.")
        return _back("signup")
    if password != password_repeat:
        flash(request, "The passwords don't match.")
        return _back("signup")
    if err := validate_new_password(password):
        flash(request, err)
        return _back("signup")

    session.add(User(email=email, password_hash=hash_password(password)))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        flash(request, "An account with this email already exists.")
        return _back("signup")
    flash(request, "Account created. You can sign in now.", "success")
    return _back()


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
