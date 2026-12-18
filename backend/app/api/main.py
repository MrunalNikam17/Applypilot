"""FastAPI application entrypoint."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.applications.routes import router as applications_router
from app.core.config import get_settings
from app.dashboard.routes import router as dashboard_router
from app.matching.routes import router as matching_router
from app.profile.routes import router as profile_router


class PublicRateLimitMiddleware(BaseHTTPMiddleware):
    """Small in-process rate limit for public/demo deployments."""

    def __init__(self, app: object, requests_per_minute: int) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self.requests_per_minute = requests_per_minute
        self.requests: dict[str, deque[float]] = {}

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        now = time.monotonic()
        client = request.client.host if request.client else "unknown"
        window = self.requests.setdefault(client, deque())
        while window and now - window[0] > 60.0:
            window.popleft()
        if len(window) >= self.requests_per_minute:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please wait a moment and try again."},
            )
        window.append(now)
        response = await call_next(request)
        return response


class PublicReadOnlyMiddleware(BaseHTTPMiddleware):
    """Reject state-changing requests on public demo deployments."""

    def __init__(self, app: object, public_demo: bool) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self.public_demo = public_demo

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if (
            self.public_demo
            and request.method not in {"GET", "HEAD", "OPTIONS"}
        ):
            return JSONResponse(
                status_code=403,
                content={"detail": "This public demo is read-only."},
            )
        return await call_next(request)


def create_app() -> FastAPI:
    """Create the API application and mount its routers."""
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if settings.environment == "production":
            missing: list[str] = []
            if not settings.database_url:
                missing.append("DATABASE_URL")
            if not settings.cors_allowed_origins:
                missing.append("CORS_ALLOWED_ORIGINS")
            if missing:
                raise RuntimeError(
                    "Production startup failed; missing required environment variables: "
                    + ", ".join(missing)
                )
        yield

    application = FastAPI(title="ApplyPilot API", lifespan=lifespan)
    origins = [
        origin.strip()
        for origin in settings.cors_allowed_origins.split(",")
        if origin.strip()
    ]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(
        PublicRateLimitMiddleware,
        requests_per_minute=settings.rate_limit_requests_per_minute,
    )
    application.add_middleware(
        PublicReadOnlyMiddleware,
        public_demo=settings.public_demo,
    )
    application.add_api_route(
        "/health",
        lambda: {"status": "ok"},
        methods=["GET"],
        include_in_schema=True,
    )
    application.include_router(matching_router)
    application.include_router(profile_router)
    application.include_router(dashboard_router)
    application.include_router(applications_router)
    return application


app = create_app()
