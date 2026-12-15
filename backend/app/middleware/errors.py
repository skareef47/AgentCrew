"""Consistent JSON error responses for the whole API."""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import AppError

logger = logging.getLogger(__name__)


class CatchAllMiddleware:
    """Last-resort ASGI middleware: turn any unhandled 500 into JSON.

    Starlette routes bare ``Exception`` handlers through ServerErrorMiddleware,
    which sits *outside* CORS — so a 500 reaches the browser with no CORS
    headers and fetch() reports a meaningless "NetworkError". This middleware
    is registered before CORS (so CORS wraps it) and catches everything first.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        except Exception as exc:  # noqa: BLE001 - deliberate catch-all
            logger.exception("Unhandled error on %s %s", scope.get("method"), scope.get("path"))
            response = JSONResponse(
                status_code=500,
                content=error_payload("internal_error", "Internal server error"),
            )
            await response(scope, receive, send)


def error_payload(code: str, message: str, details=None) -> dict:
    body: dict = {"error": {"code": code, "message": message}}
    if details is not None:
        body["error"]["details"] = details
    return body


def _jsonable(value):
    """Recursively convert validation-error details to JSON-safe values.

    Pydantic's exc.errors() puts the raw ``ValueError`` in ``ctx`` — not
    JSON serializable, which would crash the 422 handler itself.
    """
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Exception):
        return str(value)
    return value


def register_error_handlers(app: FastAPI) -> None:
    # Added before CORSMiddleware in main.py, so CORS ends up wrapping this.
    app.add_middleware(CatchAllMiddleware)

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError):
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content=error_payload("validation_error", "Request validation failed", _jsonable(exc.errors())),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_handler(_request: Request, exc: StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload("http_error", str(exc.detail)),
        )

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content=error_payload("internal_error", "Internal server error"),
        )
