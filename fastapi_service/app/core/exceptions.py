from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
	code = "internal_error"
	status_code = 500
	message = "Something went wrong."

	def __init__(self, message: str | None = None) -> None:
		super().__init__(message or self.message)
		if message:
			self.message = message


class NotAuthenticated(ApiError):
	code = "not_authenticated"
	status_code = 401
	message = "Authentication required."


class InvalidCredentials(NotAuthenticated):
	"""The identifier or the password was wrong, without saying which.

	Frappe returns one message for an unknown user and for a bad password alike
	(auth.py:260 and :271). Naming which half failed turns the sign-in form into
	a way to test whether an account exists, so both land here.
	"""

	code = "invalid_credentials"
	status_code = 401
	message = "Invalid username or password."


class MissingCredentials(ApiError):
	"""Username or password arrived blank."""

	code = "missing_credentials"
	status_code = 400
	message = "Enter both your username and your password."


class AccountDisabled(ApiError):
	"""The password was correct, but the account is switched off.

	Safe to name explicitly. Frappe only reports this after the password has
	already verified: find_by_credentials() returns disabled users too
	(user.py:743), and authenticate() checks `not user.is_authenticated` first
	and only reaches the disabled branch on the `elif` (auth.py:268-274). So
	seeing this message means the caller already knew the password, and it
	discloses nothing to someone guessing.
	"""

	code = "account_disabled"
	status_code = 403
	message = "This account is disabled. Ask your CellOS administrator to re-enable it."


class PasswordExpired(ApiError):
	"""Frappe forced a reset before it will issue a session."""

	code = "password_expired"
	status_code = 401
	message = "Your password has expired. Set a new one to continue."


class Forbidden(ApiError):
	code = "forbidden"
	status_code = 403
	message = "Not permitted."


class NotFound(ApiError):
	"""The thing asked for does not exist.

	Kept distinct from `Forbidden`: answering 403 for a hospital with no
	accreditation letter told the caller they were not allowed, when in fact
	they were allowed and there was simply nothing to render.
	"""

	code = "not_found"
	status_code = 404
	message = "Not found."


class Conflict(ApiError):
	"""The record changed after the form was opened.

	Distinct from `InvalidRequest`: a 400 invites the person to correct what
	they typed, and there is nothing wrong with what they typed. The fix is to
	reload and reapply.
	"""

	code = "conflict"
	status_code = 409
	message = "This record was changed by someone else. Please reload and try again."


class InvalidRequest(ApiError):
	code = "invalid_request"
	status_code = 400
	message = "Invalid request."


class TwoFactorRequired(ApiError):
	code = "two_factor_required"
	status_code = 501
	message = "Two-factor sign-in is not supported by this API yet."


class RateLimited(ApiError):
	code = "rate_limited"
	status_code = 429
	message = "Too many requests. Try again later."


class BackendMissing(ApiError):
	"""The cellos_backend app is not installed on the site being served.

	Frappe answers 417 for a method it cannot import, which is what an
	uninstalled app looks like from outside. Worth its own code: it is a
	deployment mistake, not an outage, and retrying will never fix it.
	"""

	code = "backend_missing"
	status_code = 503

	def __init__(self, message: str | None = None) -> None:
		super().__init__(
			message or "The CellOS backend app is not installed on this site."
		)


class UpstreamUnavailable(ApiError):
	code = "upstream_unavailable"
	status_code = 503
	message = "Cannot reach the CellOS server."


def ok(data: object = None) -> dict:
	return {"ok": True, "data": {} if data is None else data}


def failed(code: str, message: str) -> dict:
	return {"ok": False, "error": {"code": code, "message": message}}


def register_exception_handlers(app: FastAPI) -> None:
	@app.exception_handler(ApiError)
	async def handle_api_error(_: Request, exc: ApiError) -> JSONResponse:
		return JSONResponse(status_code=exc.status_code, content=failed(exc.code, exc.message))

	@app.exception_handler(RequestValidationError)
	async def handle_validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
		return JSONResponse(
			status_code=400,
			content=failed("invalid_request", "Invalid request."),
		)

	@app.exception_handler(StarletteHTTPException)
	async def handle_http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
		mapping = {
			401: ("not_authenticated", "Authentication required."),
			403: ("forbidden", "Not permitted."),
			404: ("not_found", "Not found."),
			405: ("invalid_request", "Method not allowed."),
			429: ("rate_limited", "Too many requests. Try again later."),
		}
		code, message = mapping.get(exc.status_code, ("internal_error", "Something went wrong."))
		return JSONResponse(status_code=exc.status_code, content=failed(code, message))

	@app.exception_handler(Exception)
	async def handle_unexpected(_: Request, __: Exception) -> JSONResponse:
		return JSONResponse(
			status_code=500,
			content=failed("internal_error", "Something went wrong."),
		)
