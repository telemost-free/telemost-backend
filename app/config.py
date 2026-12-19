from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parent.parent / ".env",
        extra="ignore",
    )

    database_url: str = "postgresql+asyncpg://telemost:telemost@localhost:5432/telemost"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    stun_urls: str = "stun:stun.l.google.com:19302"
    turn_urls: str = "turn:45.92.140.108:3478,turns:45.92.140.108:5349"
    turn_secret: str = ""
    turn_ttl_seconds: int = 3600

    yandex_client_id: str = ""
    yandex_client_secret: str = ""
    yandex_redirect_uri: str = "https://botvgtuguide.ru/api/auth/yandex/callback"
    frontend_url: str = "https://botvgtuguide.ru"
    session_ttl_days: int = 30

    @property
    def cookie_secure(self) -> bool:
        return self.yandex_redirect_uri.startswith("https://")

    @property
    def cors_allowed_origins(self) -> list[str]:
        return _split_csv(self.cors_origins)

    @property
    def stun_url_list(self) -> list[str]:
        return _split_csv(self.stun_urls)

    @property
    def turn_url_list(self) -> list[str]:
        return _split_csv(self.turn_urls)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
