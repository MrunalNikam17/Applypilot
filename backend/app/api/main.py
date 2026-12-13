"""FastAPI application entrypoint."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.applications.routes import router as applications_router
from app.core.config import get_settings
from app.dashboard.routes import router as dashboard_router
from app.matching.routes import router as matching_router
from app.profile.routes import router as profile_router


def create_app() -> FastAPI:
    """Create the API application and mount its routers."""
    application = FastAPI(title="ApplyPilot API")
    origins = [
        origin.strip()
        for origin in get_settings().cors_allowed_origins.split(",")
        if origin.strip()
    ]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(matching_router)
    application.include_router(profile_router)
    application.include_router(dashboard_router)
    application.include_router(applications_router)
    return application


app = create_app()
