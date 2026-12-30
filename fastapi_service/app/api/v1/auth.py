from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.api.deps import (
	AuthServiceDep,
	ClientIpDep,
	CsrfGuard,
	ForgotPasswordRateLimit,
	LoginRateLimit,
	SessionIdDep,
	SettingsDep,
)
from app.core.exceptions import ok
from app.core.security import clear_session_cookies, new_csrf_token, set_session_cookies
from app.schemas.auth import ForgotPasswordRequest, LoginRequest

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", dependencies=[LoginRateLimit])
async def login(
	payload: LoginRequest,
	response: Response,
	service: AuthServiceDep,
	settings: SettingsDep,
	ip: ClientIpDep,
) -> dict:
	outcome = await service.login(
		payload.usr.strip(),
		payload.pwd.get_secret_value(),
		otp=payload.otp,
		tmp_id=payload.tmp_id,
		client_ip=ip,
	)

	# A second factor is outstanding. 200 with no session: the caller re-submits
	# the credentials with the code.
	if outcome.status == "two_factor_required":
		return JSONResponse(
			status_code=200,
			content=ok(
				{
					"status": "two_factor_required",
					"tmp_id": outcome.tmp_id,
					"prompt": outcome.prompt,
				}
			),
		)

	if outcome.status == "password_reset_required" or outcome.sid is None or outcome.session is None:
		body = ok({"status": "password_reset_required", "reset_url": outcome.reset_url})
		# Mirrored at the top level so a client written against Frappe's own
		# login response can read this one without special-casing it.
		body["message"] = "Password Reset"
		body["redirect_to"] = outcome.reset_url
		return JSONResponse(status_code=200, content=body)

	csrf_token = new_csrf_token()
	set_session_cookies(response, settings, outcome.sid, csrf_token)
	return ok({"status": "authenticated", **outcome.session.model_dump(), "csrf_token": csrf_token})


@router.get("/me")
async def me(
	request: Request,
	response: Response,
	service: AuthServiceDep,
	settings: SettingsDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
) -> dict:
	session = await service.session(sid, client_ip=ip)

	# A session that outlived its CSRF cookie still needs a token to write with.
	csrf_token = request.cookies.get(settings.csrf_cookie_name)
	if not csrf_token and sid:
		csrf_token = new_csrf_token()
		set_session_cookies(response, settings, sid, csrf_token)

	return ok({**session.model_dump(), "csrf_token": csrf_token})


@router.post("/logout", dependencies=[CsrfGuard])
async def logout(
	response: Response,
	service: AuthServiceDep,
	settings: SettingsDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
) -> dict:
	await service.logout(sid, client_ip=ip)
	clear_session_cookies(response, settings)
	return ok({"message": "Signed out."})


@router.post("/forgot-password", dependencies=[ForgotPasswordRateLimit])
async def forgot_password(
	payload: ForgotPasswordRequest,
	service: AuthServiceDep,
	ip: ClientIpDep,
) -> dict:
	message = await service.forgot_password(payload.user.strip(), client_ip=ip)
	return ok({"message": message})
