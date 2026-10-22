from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ENVIRONMENT: Literal["development", "production"] = "development"

    DB_URL: str = "postgresql+asyncpg://case_study:case_study@127.0.0.1:55432/case_study"

    OPENAI_API_KEY: SecretStr = Field(default=..., min_length=1)

    CAREER_MATCHING_MODEL: str = "gpt-5.6-luna"
    CAREER_MATCHING_FALLBACK_MODEL: str = "gpt-5.4-mini"
    CAREER_MATCHING_JEV_ENABLED: bool = False
    CAREER_MATCHING_JEV_MODEL: str = "jev-latest"
    CAREER_MATCHING_JEV_YES_MIN: float = 0.95
    CAREER_MATCHING_JEV_NO_MAX: float = 0.05
    TYPESAFE_API_KEY: SecretStr | None = None

    @model_validator(mode="after")
    def validate_jev_configuration(self) -> "Settings":
        if self.CAREER_MATCHING_JEV_ENABLED and not (self.TYPESAFE_API_KEY and self.TYPESAFE_API_KEY.get_secret_value().strip()):
            raise ValueError("TYPESAFE_API_KEY is required when CAREER_MATCHING_JEV_ENABLED is true")
        if not 0 <= self.CAREER_MATCHING_JEV_NO_MAX < self.CAREER_MATCHING_JEV_YES_MIN <= 1:
            raise ValueError("Jev probability thresholds must satisfy 0 <= NO_MAX < YES_MIN <= 1")
        if self.CAREER_MATCHING_JEV_ENABLED and not self.CAREER_MATCHING_JEV_MODEL.strip():
            raise ValueError("CAREER_MATCHING_JEV_MODEL must be nonempty when Jev is enabled")
        return self


env = Settings()
