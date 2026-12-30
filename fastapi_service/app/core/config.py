from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
	model_config = SettingsConfigDict(
		env_file=".env",
		env_file_encoding="utf-8",
		env_prefix="CELLOS_",
		extra="ignore",
	)

	app_name: str = "CellOS API"
	api_v1_prefix: str = "/api/v1"
	debug: bool = False

	frappe_base_url: str = "http://127.0.0.1:8000"
	frappe_timeout_seconds: float = 20.0

	session_cookie_name: str = "cellos_session"
	csrf_cookie_name: str = "cellos_csrf"
	csrf_header_name: str = "X-CSRF-Token"
	cookie_secure: bool = False
	cookie_samesite: str = "lax"
	cookie_path: str = "/"
	session_max_age_seconds: int = 60 * 60 * 8

	cors_origins: list[str] = Field(default_factory=list)

	# Peers whose X-Forwarded-For is believed. Anything not listed here has its
	# socket address used instead, so a client cannot forge its own rate-limit
	# key by sending the header itself.
	trusted_proxies: set[str] = Field(default_factory=lambda: {"127.0.0.1", "::1"})

	# Per-IP limits. Sign-in is the credential-stuffing surface; the reset form
	# sends real email, so it is held much tighter.
	login_rate_limit: int = 10
	login_rate_window_seconds: float = 60.0
	forgot_password_rate_limit: int = 3
	forgot_password_rate_window_seconds: float = 3600.0

	read_db_url: str | None = None
	read_db_pool_size: int = 5


@lru_cache
def get_settings() -> Settings:
	return Settings()
