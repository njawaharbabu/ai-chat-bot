"""FastAPI application entrypoint for the NRI India Desk FEMA Assistant."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import get_settings
from app.db import get_engine, init_db
from app.routers.assistant import router as assistant_router
from app.rules.fema_rules import EFFECTIVE_DATE, RULE_VERSION

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize database schema on startup and dispose engine on shutdown."""
    init_db()
    yield
    get_engine().dispose()


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="NRI India Desk — In-App FEMA Triage, Repatriation Pre-Check, Checklist & Advocate Escalation Assistant",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(assistant_router)

    @app.get("/health", tags=["Health"])
    def health_check():
        return {
            "status": "ok",
            "app": settings.app_name,
            "llm_provider": settings.llm_provider,
            "rule_version": RULE_VERSION,
            "effective_date": EFFECTIVE_DATE,
        }

    @app.get("/", include_in_schema=False)
    def chat_ui():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/widget.js", include_in_schema=False)
    def embed_widget():
        return FileResponse(STATIC_DIR / "widget.js", media_type="application/javascript")

    return app


app = create_app()
