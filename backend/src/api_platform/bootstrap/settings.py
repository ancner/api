"""Validate configuration without exposing connection secrets in errors."""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from api_platform.domain.client_address import parse_trusted_proxies


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="API_", env_file=None, extra="ignore", hide_input_in_errors=True
    )

    environment: Literal["development", "test", "production"] = "development"
    device_tasks_enabled: bool = False
    devices_enabled: bool = False
    device_presence_enabled: bool = False
    device_heartbeat_interval_seconds: int = Field(default=60, ge=10, le=600)
    device_offline_after_seconds: int = Field(default=180, ge=30, le=3600)
    database_url: SecretStr
    redis_url: SecretStr
    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=0, ge=0, le=100)
    db_pool_timeout_seconds: float = Field(default=5, gt=0, le=120)
    db_connect_timeout_seconds: float = Field(default=5, gt=0, le=120)
    db_statement_timeout_ms: int = Field(default=10000, ge=1)
    db_lock_timeout_ms: int = Field(default=3000, ge=1)
    redis_timeout_seconds: float = Field(default=3, gt=0, le=120)
    redis_max_connections: int = Field(default=20, ge=1, le=1000)
    # Reverse proxies whose X-Forwarded-For is believed, as IPs/networks (ADR-049); empty = none.
    trusted_proxies: str = ""

    @model_validator(mode="after")
    def validate_presence(self) -> "Settings":
        parse_trusted_proxies(self.trusted_proxies)
        if self.device_tasks_enabled and not self.devices_enabled:
            raise ValueError("Device tasks require device management")
        if self.device_presence_enabled and not self.devices_enabled:
            raise ValueError("Device presence requires device management")
        if self.device_offline_after_seconds < 3 * self.device_heartbeat_interval_seconds:
            raise ValueError("Device offline threshold requires at least three heartbeat intervals")
        return self

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
            if url.drivername == "sqlite+aiosqlite":
                # Local development only: SQLite cannot reproduce PostgreSQL locking semantics.
                if info.data.get("environment") == "development" and url.database:
                    return value
                raise ValueError
            valid = (
                url.drivername == "postgresql+asyncpg"
                and bool(url.host)
                and bool(url.database)
                and bool(url.username)
                and (url.port is None or 1 <= url.port <= 65535)
            )
        except (ArgumentError, ValueError):
            valid = False
        if not valid:
            raise ValueError("Expected a PostgreSQL asyncpg URL with host, database and user")
        return value

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        try:
            url = urlsplit(value.get_secret_value())
            if url.scheme == "memory":
                # Local development only: an in-process stand-in for Redis.
                if info.data.get("environment") == "development":
                    return value
                raise ValueError
            valid = (
                url.scheme in {"redis", "rediss"}
                and bool(url.hostname)
                and (url.port is None or 1 <= url.port <= 65535)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Expected a redis or rediss URL with a host")
        return value
