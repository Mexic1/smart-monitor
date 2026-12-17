from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app.context import AppContext, get_ctx
from app.models import User
from app.security import current_user_optional

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")


def _pop_flash(request: Request) -> list[list[str]]:
    return request.session.pop("_flash", [])


@router.get("/login")
def login_page(
    request: Request,
    tab: str = "signin",
    user: User | None = Depends(current_user_optional),
    ctx: AppContext = Depends(get_ctx),
):
    if user:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "flashes": _pop_flash(request),
            "tab": "signup" if tab == "signup" and ctx.settings.allow_signup else "signin",
            "allow_signup": ctx.settings.allow_signup,
        },
    )


@router.get("/")
def dashboard(
    request: Request,
    user: User | None = Depends(current_user_optional),
    ctx: AppContext = Depends(get_ctx),
):
    if not user:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "user": user,
            "device_id": ctx.settings.device_id,
            "simulator": ctx.settings.iot_mode == "simulator",
        },
    )
