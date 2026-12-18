"""FastAPI application entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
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
from app.db.session import get_session_factory
from app.matching.routes import router as matching_router
from app.profile.routes import router as profile_router
from app.profile.visitor import (
    PROFILE_ID_HEADER,
    cleanup_inactive_visitor_profiles,
    extract_client_ip,
)

logger = logging.getLogger(__name__)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_PUBLIC_ALLOWED_WRITES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PUT", re.compile(r"^/profile$")),
    ("POST", re.compile(r"^/profile/resume$")),
    ("POST", re.compile(r"^/profile/sample$")),
    ("POST", re.compile(r"^/profile/reset$")),
    ("POST", re.compile(r"^/applications$")),
    ("PATCH", re.compile(r"^/applications/\d+$")),
    ("POST", re.compile(r"^/matches/recompute$")),
)


def _is_public_write_allowed(method: str, path: str) -> bool:
    if method in _SAFE_METHODS:
        return True
    return any(m == method and pattern.match(path) for m, pattern in _PUBLIC_ALLOWED_WRITES)


class PublicRateLimitMiddleware(BaseHTTPMiddleware):
    """Per-IP and per-profile sliding-window rate limit plus public-demo write gate."""

    def __init__(
        self,
        app: object,
        requests_per_minute: int,
        per_profile_per_minute: int = 60,
        *,
        public_demo: bool = False,
    ) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self.requests_per_minute = requests_per_minute
        self.per_profile_per_minute = per_profile_per_minute
        self.public_demo = public_demo
        self.ip_requests: dict[str, deque[float]] = {}
        self.profile_requests: dict[str, deque[float]] = {}

    def _consume(self, buckets: dict[str, deque[float]], key: str, limit: int, now: float) -> bool:
        window = buckets.setdefault(key, deque())
        while window and now - window[0] > 60.0:
            window.popleft()
        if len(window) >= limit:
            return False
        window.append(now)
        if len(buckets) > 2000:
            stale = [k for k, v in buckets.items() if not v or now - v[-1] > 60.0]
            for k in stale:
                buckets.pop(k, None)
        return True

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if self.public_demo and not _is_public_write_allowed(
            request.method.upper(), request.url.path
        ):
            return JSONResponse(
                status_code=403,
                content={"detail": "This write endpoint is disabled in public demo mode."},
            )

        now = time.monotonic()
        client = extract_client_ip(request)
        if not self._consume(self.ip_requests, client, self.requests_per_minute, now):
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please wait a moment and try again."},
            )

        profile_id = request.headers.get(PROFILE_ID_HEADER, "").strip()
        if profile_id and not self._consume(
            self.profile_requests, profile_id, self.per_profile_per_minute, now
        ):
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests for this profile. Please wait a moment."},
            )

        return await call_next(request)


async def _periodic_visitor_cleanup(interval_seconds: int = 86400) -> None:
    while True:
        try:
            with get_session_factory()() as db:
                deleted = cleanup_inactive_visitor_profiles(db)
                if deleted:
                    logger.info("Deleted %d inactive visitor profiles.", deleted)
        except Exception:
            logger.debug("Skipping scheduled visitor cleanup (database unavailable).")
        await asyncio.sleep(interval_seconds)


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
        cleanup_task: asyncio.Task[None] | None = None
        if settings.environment != "local" or settings.public_demo:
            cleanup_task = asyncio.create_task(_periodic_visitor_cleanup())
        try:
            yield
        finally:
            if cleanup_task is not None:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cleanup_task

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
        per_profile_per_minute=settings.rate_limit_per_profile_per_minute,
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
