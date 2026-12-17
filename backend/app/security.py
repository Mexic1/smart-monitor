import bcrypt
from fastapi import Depends, HTTPException, Request, WebSocket, status
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import User

# bcrypt only uses the first 72 bytes; reject longer passwords instead of
# silently truncating them.
MAX_PASSWORD_BYTES = 72
MIN_PASSWORD_LEN = 8


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


# Used to keep login timing identical whether or not the e-mail exists.
_DUMMY_HASH = hash_password("timing-equaliser")


def check_login(session: Session, email: str, password: str) -> User | None:
    user = session.query(User).filter_by(email=email.lower()).one_or_none()
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return None
    return user if verify_password(password, user.password_hash) else None


def validate_new_password(password: str) -> str | None:
    """Return an error message, or None if the password is acceptable."""
    if len(password) < MIN_PASSWORD_LEN:
        return f"The password must be at least {MIN_PASSWORD_LEN} characters long."
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        return "The password is too long."
    return None


def current_user_optional(request: Request, session: Session = Depends(get_session)) -> User | None:
    uid = request.session.get("uid")
    return session.get(User, uid) if uid else None


def current_user(user: User | None = Depends(current_user_optional)) -> User:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return user


def websocket_user_id(ws: WebSocket) -> int | None:
    return ws.session.get("uid")
