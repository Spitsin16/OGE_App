from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    postgres_host: str = "127.0.0.1"
    postgres_db: str
    postgres_port: int
    postgres_password: SecretStr
    postgres_user: str
    jwt_secret_key: SecretStr
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30
    yandex_api_key: SecretStr | None = None
    yandex_folder_id: str | None = None
    yandex_model: str = "yandexgpt-5.1"

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
