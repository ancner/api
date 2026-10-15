"""Opt-in data configuration. Binding validation is required before composing services."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.infrastructure.data_crypto import KeyRing, parse_key_map


class DataSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="API_DATA_", env_file=None, extra="ignore", hide_input_in_errors=True
    )
    enabled: bool = False
    claims_enabled: bool = False
    encryption_keys: SecretStr | None = None
    active_encryption_key_id: str | None = None
    dedup_keys: SecretStr | None = None
    active_dedup_key_id: str | None = None

    def key_ring(self) -> KeyRing:
        if (
            not self.enabled
            or self.encryption_keys is None
            or self.dedup_keys is None
            or self.active_encryption_key_id is None
            or self.active_dedup_key_id is None
        ):
            raise DataUnavailableError()
        return KeyRing(
            parse_key_map(self.encryption_keys.get_secret_value()),
            parse_key_map(self.dedup_keys.get_secret_value()),
            self.active_encryption_key_id,
            self.active_dedup_key_id,
        )
