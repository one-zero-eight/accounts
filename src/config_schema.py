from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator, model_validator


class Environment(StrEnum):
    DEVELOPMENT = "development"
    PRODUCTION = "production"
    TESTING = "testing"


class SettingsEntityModel(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True, extra="forbid", hide_input_in_errors=True)


class InnopolisSSO(SettingsEntityModel):
    """Innopolis SSO settings (only for production)"""

    client_id: str
    "Client ID for Innopolis SSO"
    client_secret: SecretStr
    "Client secret for Innopolis SSO"
    redirect_uri: str
    "Redirect URI for Innopolis SSO"
    resource_id: str | None = None
    "Resource ID for Innopolis SSO (optional); Used for Sports API access"


class Telegram(SettingsEntityModel):
    bot_username: str
    "Bot username for Telegram"
    bot_token: SecretStr
    "Bot token for Telegram"


class Accounts(SettingsEntityModel):
    """InNoHassle Accounts integration settings"""

    api_url: str = "https://api.innohassle.ru/accounts/v0"
    "API URL for InNoHassle Accounts"
    api_key: SecretStr
    "Development API key for accessing production Accounts as its owner"

    @field_validator("api_key")
    @classmethod
    def require_development_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("inh_svc_dev_"):
            raise ValueError("prod_accounts requires a development API key bound to its owner")
        return value


class Authentication(SettingsEntityModel):
    allowed_domains: list[str] = ["localhost", "127.0.0.1", "0.0.0.0"]
    "Allowed domains for redirecting after authentication"
    jwt_private_key: SecretStr | None = None
    "Private key for Sport and legacy JWTs. Use 'openssl genrsa -out private.pem 2048' to generate keys"
    jwt_public_key: str | None = None
    "Public key for Sport and legacy JWTs. Use 'openssl rsa -in private.pem -pubout -out public.pem' to generate keys"
    internal_signing_key: SecretStr | None = None
    "Production Ed25519 private PEM; never shared with services"
    internal_signing_kid: str | None = None
    "Current production signing key ID"
    previous_internal_keys: list[dict] = []
    "Public JWKs retained during signing-key rotation"
    session_secret_key: SecretStr
    "Secret key for sessions. Use 'openssl rand -hex 32' to generate keys"


class Mongo(SettingsEntityModel):
    uri: SecretStr
    "MongoDB database connection URI"


class Settings(SettingsEntityModel):
    """
    Settings for the application. Get settings from `settings.yaml` file.
    """

    app_root_path: str = ""
    "Prefix for the API path (e.g. '/api/v0')"
    environment: Environment
    "App environment"
    mongo: Mongo
    "MongoDB settings"
    web_url: str
    "Web URL for the frontend part of InNoHassle-Accounts"
    cors_allow_origins_regex: str = r"^(https://innohassle\.ru|https://\w+\.innohassle\.ru|https://local\.innohassle\.ru(:30[0-9][0-9])?|http://localhost(:[38]0[0-9][0-9])?|http://127\.0\.0\.1(:[38]0[0-9][0-9])?)$"
    "Allowed origins for CORS: from which domains requests to the API are allowed"
    auth: Authentication
    "Authentication settings"
    innopolis_sso: InnopolisSSO | None = None
    "Innopolis SSO settings (only for production)"
    telegram: Telegram | None = None
    "Telegram settings"
    proxy_url: str | None = None
    "Proxy for telegram"
    prod_accounts: Accounts | None = None
    "Use production InNoHassle Accounts API for authentication in local development"

    @model_validator(mode="after")
    def require_production_keys(self) -> "Settings":
        if bool(self.auth.jwt_private_key) != bool(self.auth.jwt_public_key):
            raise ValueError("Configure both RS256 keys, or let development Accounts generate both")
        if bool(self.auth.internal_signing_key) != bool(self.auth.internal_signing_kid):
            raise ValueError("Configure both the internal signing key and its kid")
        if self.environment == Environment.PRODUCTION:
            if not self.auth.internal_signing_key or not self.auth.internal_signing_kid:
                raise ValueError("Production requires an internal Ed25519 key and kid")
            if not self.auth.jwt_private_key or not self.auth.jwt_public_key:
                raise ValueError("Sport and legacy credentials require RSA keys in production")
        return self

    @classmethod
    def from_yaml(cls, path: Path) -> "Settings":
        with open(path, encoding="utf-8") as f:
            yaml_config: dict = yaml.safe_load(f)
            yaml_config.pop("$schema", None)

        return cls.model_validate(yaml_config)

    @classmethod
    def save_schema(cls, path: Path) -> None:
        with open(path, "w", encoding="utf-8") as f:
            schema = {"$schema": "https://json-schema.org/draft-07/schema", **cls.model_json_schema()}
            schema["properties"]["$schema"] = {
                "description": "Path to the schema file",
                "title": "Schema",
                "type": "string",
            }
            yaml.dump(schema, f, sort_keys=False)
