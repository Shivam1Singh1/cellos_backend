from typing import Annotated

from fastapi import Depends, Request

from app.core.client_ip import client_ip
from app.core.config import Settings, get_settings
from app.core.exceptions import Forbidden, NotAuthenticated
from app.core.ratelimit import limiter
from app.core.security import UNSAFE_METHODS, csrf_matches
from app.integrations.frappe_client import FrappeClient
from app.repositories.user import UserRepository
from app.services.auth import AuthService

SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_frappe_client(settings: SettingsDep) -> FrappeClient:
	return FrappeClient(settings)


def get_user_repository(
	client: Annotated[FrappeClient, Depends(get_frappe_client)],
) -> UserRepository:
	return UserRepository(client)


def get_auth_service(
	users: Annotated[UserRepository, Depends(get_user_repository)],
) -> AuthService:
	return AuthService(users)


def get_session_id(request: Request, settings: SettingsDep) -> str | None:
	return request.cookies.get(settings.session_cookie_name)


def get_client_ip(request: Request, settings: SettingsDep) -> str:
	return client_ip(request, settings.trusted_proxies)


def require_csrf(request: Request, settings: SettingsDep) -> None:
	"""Session first, then the double-submit check.

	Order matters for what the caller is told. Without a session there is no
	CSRF cookie either, so checking CSRF first answered 403 "not permitted" to
	someone who was simply signed out - and the screen then offers to fix a
	permission problem that does not exist. Checking the session first makes
	that a 401, which the client already knows how to handle by signing in
	again.

	The CSRF check itself is unchanged: only same-origin script can read the
	cookie to set the header, so a form or image posted from another site
	cannot satisfy both.
	"""
	if request.method.upper() not in UNSAFE_METHODS:
		return

	if not request.cookies.get(settings.session_cookie_name):
		raise NotAuthenticated()

	cookie_token = request.cookies.get(settings.csrf_cookie_name)
	header_token = request.headers.get(settings.csrf_header_name)
	if not csrf_matches(cookie_token, header_token):
		raise Forbidden("CSRF token missing or invalid.")


def rate_limit_login(
	settings: SettingsDep,
	ip: Annotated[str, Depends(get_client_ip)],
) -> None:
	limiter.check(
		f"login:{ip}",
		settings.login_rate_limit,
		settings.login_rate_window_seconds,
	)


def rate_limit_forgot_password(
	settings: SettingsDep,
	ip: Annotated[str, Depends(get_client_ip)],
) -> None:
	limiter.check(
		f"forgot:{ip}",
		settings.forgot_password_rate_limit,
		settings.forgot_password_rate_window_seconds,
	)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
FrappeClientDep = Annotated[FrappeClient, Depends(get_frappe_client)]
SessionIdDep = Annotated[str | None, Depends(get_session_id)]
ClientIpDep = Annotated[str, Depends(get_client_ip)]
CsrfGuard = Depends(require_csrf)
LoginRateLimit = Depends(rate_limit_login)
ForgotPasswordRateLimit = Depends(rate_limit_forgot_password)
