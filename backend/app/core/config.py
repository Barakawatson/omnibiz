from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OMNIBIZ_", env_file=".env", extra="ignore")

    # FAIL CLOSED: unset means production, which REQUIRES a real signing key and never writes one to disk.
    # Set OMNIBIZ_ENV=development locally (persisted dev key in ~/.omnibiz) or test (ephemeral key, used by pytest).
    env: str = "production"

    database_url: str = "mysql+aiomysql://omnibiz:omnibiz@127.0.0.1:3307/omnibiz"
    sync_database_url: str = "mysql+pymysql://omnibiz:omnibiz@127.0.0.1:3307/omnibiz"
    redis_url: str = "redis://127.0.0.1:6380/0"

    # Ed25519 private key, PEM. Empty -> an ephemeral key is generated per process
    # (fine for dev/tests; production MUST set it or tokens die on every restart).
    jwt_private_key_pem: str = ""
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    impersonation_max_minutes: int = 60

    # Anthropic. The key is read from OMNIBIZ_ANTHROPIC_API_KEY; never committed.
    anthropic_api_key: str = ""
    ai_default_model: str = "claude-sonnet-5-5"  # decision D1
    ai_bulk_model: str = "claude-haiku-5-5"
    ai_max_tool_iterations: int = 8
    ai_max_output_tokens: int = 4096

    bcrypt_target_cost: int = 12


@lru_cache
def get_settings() -> Settings:
    return Settings()
