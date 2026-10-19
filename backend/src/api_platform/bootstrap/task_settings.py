"""Task secrets are opt-in and never loaded from an implicit environment file."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from api_platform.domain.task_rules import TaskUnavailableError
from api_platform.infrastructure.data_crypto import parse_key_map
from api_platform.infrastructure.task_crypto import TaskKeyRing


class TaskSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="API_TASK_", env_file=None, extra="ignore", hide_input_in_errors=True
    )
    encryption_keys: SecretStr | None = None
    active_encryption_key_id: str | None = None

    def key_ring(self) -> TaskKeyRing:
        if self.encryption_keys is None or self.active_encryption_key_id is None:
            raise TaskUnavailableError()
        try:
            return TaskKeyRing(
                parse_key_map(self.encryption_keys.get_secret_value()),
                self.active_encryption_key_id,
            )
        except (ValueError, RuntimeError):
            raise TaskUnavailableError() from None
