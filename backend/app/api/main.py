"""FastAPI application entrypoint."""

from fastapi import FastAPI

from app.profile.routes import router as profile_router


def create_app() -> FastAPI:
    """Create the API application and mount its routers."""
    application = FastAPI(title="ApplyPilot API")
    application.include_router(profile_router)
    return application


app = create_app()
