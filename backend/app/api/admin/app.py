"""The admin FastAPI application. Imported by the entry module, so the deploy-time snapshot holds it."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.admin.routes import router
from app.contract import ADMIN_CONTRACT_VERSION

NO_STORE = {"Cache-Control": "no-store"}

app = FastAPI(
    title="Culvert admin",
    version=ADMIN_CONTRACT_VERSION,
    description="Operator routes for limits, bans, health and metrics. No MinusPod release calls them.",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.include_router(router, prefix="/admin/v1")


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Say that a request was invalid and nothing else: a default answer would echo the input."""
    return JSONResponse({"error": "invalid_request"}, status_code=422, headers=NO_STORE)


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    names = {401: "unauthorized", 404: "not_found", 405: "method_not_allowed"}
    error = names.get(exc.status_code, "error")
    return JSONResponse(
        {"error": error}, status_code=exc.status_code, headers={**NO_STORE, **(exc.headers or {})}
    )


@app.exception_handler(Exception)
async def internal_error(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"error": "internal_error"}, status_code=500, headers=NO_STORE)


# Built here so the snapshot holds the middleware stack, not the first request.
app.middleware_stack = app.build_middleware_stack()
