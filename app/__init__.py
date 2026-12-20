"""
Инициализация пакета app.

Здесь собирается FastAPI-приложение: подключаются роутеры,
настраивается CORS, события старта/остановки.
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import init_db, close_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Действия при старте приложения
    await init_db()
    yield
    # Действия при остановке приложения
    await close_db()


def create_app() -> FastAPI:
    """
    Фабрика приложения FastAPI.
    """
    settings = get_settings()

    app = FastAPI(
        title="Telemost Backend",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Подключение роутеров
    from app.auth import router as auth_router
    from app.recordings import router as recordings_router
    from app.signaling.router import router as signaling_router

    app.include_router(auth_router)
    app.include_router(recordings_router)
    app.include_router(signaling_router)

    @app.get("/health", tags=["health"])
    async def health_check():
        return {"status": "ok"}

    return app


app = create_app()
