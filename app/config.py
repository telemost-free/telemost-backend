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

    # S3-совместимое хранилище для записей встреч.
    # Что нужно для доступа: s3_endpoint (URL сервиса, например
    # https://storage.yandexcloud.net), s3_region, s3_bucket, s3_access_key и
    # s3_secret_key. Ключи храним только в .env, не в репозитории.
    s3_endpoint: str = ""
    s3_region: str = ""
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_addressing_style: str = "path"
    s3_verify_tls: bool = True
    s3_presign_put_ttl_seconds: int = 900
    s3_presign_get_ttl_seconds: int = 300
    recordings_retention_days: int = 7

    # Автоконспектирование: Whisper и LLM в облаке MWS (OpenAI-совместимый API).
    # Ключи и адрес храним только в .env, не в репозитории.
    mws_api_key: str = ""
    mws_base_url: str = ""
    mws_whisper_model: str = ""
    mws_llm_model: str = ""
    mws_timeout_seconds: int = 300

    @property
    def summary_configured(self) -> bool:
        return bool(
            self.mws_api_key
            and self.mws_base_url
            and self.mws_whisper_model
            and self.mws_llm_model
        )

    @property
    def s3_configured(self) -> bool:
        return bool(
            self.s3_endpoint
            and self.s3_bucket
            and self.s3_access_key
            and self.s3_secret_key
        )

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
