"""Pages for active users. The document list and downloads arrive in Phase 4."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.security import require_active_user
from app.templating import templates

router = APIRouter(dependencies=[Depends(require_active_user)])


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, "index.html")
