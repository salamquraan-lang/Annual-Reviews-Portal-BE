import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

# One code for "the request lost a race and can be sent again".
TRY_AGAIN = "TRY_AGAIN"

# MySQL error numbers. 1213 is a deadlock. 1205 is a row lock that was waited for too long.
RETRYABLE_MYSQL_ERRORS = (1213, 1205)


class AppError(Exception):
    def __init__(
        self, status: int, code: str, message: str, details: Any = None, headers: dict | None = None
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def bad_request(code: str, message: str) -> AppError:
    return AppError(400, code, message)


def unauthorized(message: str = "Authentication required.") -> AppError:
    return AppError(401, "UNAUTHORIZED", message)


def forbidden(code: str = "FORBIDDEN", message: str = "You are not allowed to do this.") -> AppError:
    return AppError(403, code, message)


def not_found(message: str = "Not found.") -> AppError:
    return AppError(404, "NOT_FOUND", message)


def try_again(message: str = "Other changes are being saved at the same time. Try again.") -> AppError:
    return AppError(409, TRY_AGAIN, message)


def error_response(err: AppError) -> JSONResponse:
    body: dict[str, Any] = {"code": err.code, "message": err.message}
    if err.details:
        body["details"] = err.details
    return JSONResponse({"error": body}, status_code=err.status, headers=err.headers)


def _field_errors(exc: RequestValidationError) -> list[dict[str, str]]:
    fields = []
    for e in exc.errors():
        loc = [str(p) for p in e["loc"] if p not in ("body", "query", "path")]
        message = str(e["msg"]).removeprefix("Value error, ")
        if e["type"] == "missing":
            message = "This field is required."
        fields.append({"field": ".".join(loc), "message": message})
    return fields


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        if any(e["type"] == "json_invalid" for e in exc.errors()):
            return error_response(bad_request("INVALID_JSON", "Request body is not valid JSON."))
        return error_response(
            AppError(400, "VALIDATION_ERROR", "Some fields are invalid.", _field_errors(exc))
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return error_response(not_found())
        if exc.status_code == 405:
            return error_response(AppError(405, "METHOD_NOT_ALLOWED", "Method not allowed."))
        return error_response(AppError(exc.status_code, "HTTP_ERROR", str(exc.detail)))

    @app.exception_handler(Exception)
    async def handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error", exc_info=exc)
        return error_response(AppError(500, "INTERNAL_ERROR", "Something went wrong."))

    @app.exception_handler(OperationalError)
    async def handle_database_error(request: Request, exc: OperationalError) -> JSONResponse:
        # A deadlock or a lock timeout is a lost race, not a bug. The database has already
        # undone the work, and the session is rolled back when the request ends.
        code = exc.orig.args[0] if exc.orig is not None and exc.orig.args else None
        if code in RETRYABLE_MYSQL_ERRORS:
            return error_response(try_again())
        return await handle_unexpected(request, exc)
