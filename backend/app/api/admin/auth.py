"""The admin token check and the per-request context, as FastAPI dependencies."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi.security import HTTPBearer

from app.services.admin import AdminContext
from app.utils.security import admin_token_ok

bearer = HTTPBearer(auto_error=False, description="The ADMIN_TOKEN Worker secret.")


async def context(request: Request) -> AdminContext:
    """The context the Worker entry point put in the ASGI scope."""
    found: AdminContext = request.scope["env"]
    return found


async def require_admin(
    request: Request,
    ctx: Annotated[AdminContext, Depends(context)],
    _credentials: Annotated[object, Depends(bearer)] = None,
) -> None:
    if not admin_token_ok(request.headers.get("authorization"), ctx.secrets.admin_token):
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})


async def no_store(response: Response) -> None:
    """Mark every admin answer that a route returns as not cacheable."""
    response.headers["Cache-Control"] = "no-store"
