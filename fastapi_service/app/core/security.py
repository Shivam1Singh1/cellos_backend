import hmac
import secrets

from fastapi import Response

from app.core.config import Settings

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def new_csrf_token() -> str:
	return secrets.token_urlsafe(32)


def csrf_matches(cookie_token: str | None, header_token: str | None) -> bool:
	if not cookie_token or not header_token:
		return False
	return hmac.compare_digest(cookie_token, header_token)


def set_session_cookies(response: Response, settings: Settings, sid: str, csrf_token: str) -> None:
	response.set_cookie(
		settings.session_cookie_name,
		sid,
		max_age=settings.session_max_age_seconds,
		httponly=True,
		secure=settings.cookie_secure,
		samesite=settings.cookie_samesite,
		path=settings.cookie_path,
	)
	response.set_cookie(
		settings.csrf_cookie_name,
		csrf_token,
		max_age=settings.session_max_age_seconds,
		httponly=False,
		secure=settings.cookie_secure,
		samesite=settings.cookie_samesite,
		path=settings.cookie_path,
	)


def clear_session_cookies(response: Response, settings: Settings) -> None:
	for name in (settings.session_cookie_name, settings.csrf_cookie_name):
		response.delete_cookie(
			name,
			path=settings.cookie_path,
			secure=settings.cookie_secure,
			samesite=settings.cookie_samesite,
		)
