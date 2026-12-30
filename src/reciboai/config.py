from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    data_dir: Path = Path("AppData")
    timezone: str = "America/Mexico_City"
    min_confidence: Annotated[float, Field(ge=0, le=1)] = 0.75
    gemini_api_key: SecretStr | None = None
    gemini_model: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")] = (
        "gemini-3.5-flash-lite"
    )
    telegram_bot_token: SecretStr | None = None
    telegram_allowed_chat_ids: Annotated[frozenset[int], NoDecode] = frozenset()
    webhook_url: AnyHttpUrl | None = None
    webhook_secret: SecretStr | None = None
    web_username: Annotated[str, Field(min_length=1, pattern=r"^[^:]+$")] = "reciboai"
    web_password: SecretStr | None = None

    @field_validator("telegram_allowed_chat_ids", mode="before")
    @classmethod
    def parse_chat_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(int(part.strip()) for part in value.split(",") if part.strip())
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value
