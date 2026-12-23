import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.auth_middleware import auth_middleware
from app.config import get_settings
from app.errors import register_error_handlers
from app.mailer import Mailer, create_mailer
from app.rate_limit import rate_limit_middleware
from app.routers import (
    assignments,
    audit,
    auth,
    cycles,
    departments,
    my_work,
    participants,
    peers,
    question_bank,
    reviews,
    rewards,
    scoring,
    templates,
    users,
)


async def security_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    return response


def create_app(mailer: Mailer | None = None) -> FastAPI:
    settings = get_settings()

    app = FastAPI(title="Annual Reviews Portal API", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.mailer = mailer or create_mailer()

    register_error_handlers(app)
    # Added first, so it runs inside the rate limit and the security headers.
    app.middleware("http")(auth_middleware)
    app.middleware("http")(rate_limit_middleware)
    app.middleware("http")(security_headers)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.app_url],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth.router)
    app.include_router(users.router)
    app.include_router(departments.router)
    app.include_router(cycles.router)
    app.include_router(question_bank.router)
    app.include_router(templates.router)
    app.include_router(participants.router)
    app.include_router(assignments.router)
    app.include_router(my_work.router)
    app.include_router(peers.router)
    app.include_router(reviews.router)
    app.include_router(audit.router)
    app.include_router(scoring.admin_router)
    app.include_router(scoring.personal_router)
    app.include_router(rewards.router)
    return app


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
app = create_app()
