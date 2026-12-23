"""Authentication for the whole API in one place.

Every /api request needs a valid access token, except the public paths below. The middleware only
checks who is calling. The route dependencies in app/dependencies.py still load the user from the
database and check that they are active, their role and a pending password change.
"""

from collections.abc import Awaitable, Callable

from fastapi import Request, Response

from app.errors import error_response, unauthorized
from app.security import decode_access_token

# Paths that work without signing in. Exact matches only, so a new route is protected by default.
PUBLIC_PATHS = frozenset(
    {
        "/api/health",
        "/api/auth/signup",
        "/api/auth/verify-email",
        "/api/auth/resend-verification",
        "/api/auth/login",
        # Refresh and logout use the refresh cookie, not the access token.
        "/api/auth/refresh",
        "/api/auth/logout",
        "/api/auth/forgot-password",
        "/api/auth/reset-password/validate",
        # Works signed in or not (OptionalUser).
        "/api/auth/reset-password",
    }
)


def is_public(request: Request) -> bool:
    path = request.url.path.rstrip("/") or "/"
    # CORS preflight requests carry no token. The CORS middleware answers them.
    return request.method == "OPTIONS" or not path.startswith("/api/") or path in PUBLIC_PATHS


def token_user_id(request: Request) -> int | None:
    """The user id in the request's bearer token, or None when it is missing or not valid."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    payload = decode_access_token(token.strip())
    return int(payload["sub"]) if payload else None


async def auth_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    user_id = token_user_id(request)
    # The dependencies read this instead of decoding the token again.
    request.state.token_user_id = user_id
    if user_id is None and not is_public(request):
        return error_response(unauthorized())
    return await call_next(request)
