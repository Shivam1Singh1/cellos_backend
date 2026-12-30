from typing import Any

import httpx

from app.core.config import Settings
from app.core.exceptions import (
	AccountDisabled,
	ApiError,
	BackendMissing,
	Conflict,
	Forbidden,
	InvalidCredentials,
	MissingCredentials,
	InvalidRequest,
	NotAuthenticated,
	RateLimited,
	UpstreamUnavailable,
)

LOGIN_PATH = "/api/method/login"
LOGOUT_PATH = "/api/method/logout"
SESSION_PATH = "/api/method/cellos_backend.api.v1.auth.session"
FORGOT_PASSWORD_PATH = "/api/method/cellos_backend.api.v1.auth.forgot_password"


def _envelope(body: Any) -> dict | None:
	payload = body.get("message") if isinstance(body, dict) else None
	if isinstance(payload, dict) and "ok" in payload:
		return payload
	return None


def _body(response: httpx.Response) -> Any:
	try:
		return response.json()
	except ValueError:
		return None


def _raise_for_envelope(body: Any) -> None:
	envelope = _envelope(body)
	if envelope is None or envelope.get("ok"):
		return
	error = envelope.get("error") or {}
	code = error.get("code") or "internal_error"
	message = error.get("message") or "Request failed."
	if code == "rate_limited":
		raise RateLimited(message)
	if code in {"not_authenticated", "forbidden"}:
		raise NotAuthenticated(message)
	if code == "invalid_request":
		raise InvalidRequest(message)
	raise ApiError(message)

DASHBOARD_METHOD = "/api/method/cellos_backend.api.v1.dashboard.{method}"
#: Same shape for any other api.v1 module, e.g. the PMO screens.
WHITELISTED_METHOD = "/api/method/cellos_backend.api.v1.{module}.{method}"


def _looks_uninstalled(body: Any) -> bool:
	"""Frappe says so in prose rather than with a code, so match the prose."""
	if not isinstance(body, dict):
		return False
	text = str(body.get("exception") or body.get("message") or "").lower()
	return "is not installed" in text or "failed to get method" in text


def _session_expired(body: Any) -> bool:
	"""Frappe flags a dead session on the body, not with a distinct status.

	A rejected `sid` comes back as 403 with `session_expired: 1` alongside the
	usual whitelist complaint. Without reading that flag it is indistinguishable
	from "that hospital is not yours", and the two need different answers: one is
	sign in again, the other is signing in will not help.
	"""
	return isinstance(body, dict) and bool(body.get("session_expired"))


def _raise_for_dashboard(body: Any) -> None:
	"""Envelope check that keeps forbidden distinct from not-authenticated.

	`_raise_for_envelope` folds both into NotAuthenticated, which is right for
	the auth routes: there, a rejection means the session is no good. On the
	dashboard they mean different things - 401 is "sign in again", 403 is "that
	hospital is not yours" - and the frontend shows different screens for them,
	so the distinction is preserved here.
	"""
	envelope = _envelope(body)
	if envelope is None or envelope.get("ok"):
		return
	error = envelope.get("error") or {}
	code = error.get("code") or "internal_error"
	message = error.get("message") or "Request failed."
	if code == "rate_limited":
		raise RateLimited(message)
	if code == "forbidden":
		raise Forbidden(message)
	if code == "not_authenticated":
		raise NotAuthenticated(message)
	if code == "invalid_request":
		raise InvalidRequest(message)
	# A stale-record refusal. Relayed as 409 rather than flattened into a 500,
	# because the screen has a specific thing to say about it.
	if code == "conflict":
		raise Conflict(message)
	raise ApiError(message)


class FrappeClient:
	def __init__(self, settings: Settings) -> None:
		self._settings = settings

	def _client(self, sid: str | None = None, client_ip: str | None = None) -> httpx.AsyncClient:
		cookies = {"sid": sid} if sid else None
		# Frappe reads X-Forwarded-For for request_ip (frappe/auth.py:66). Without
		# it every call looks like it came from this service, so Frappe's own
		# per-IP limits and login-attempt tracking would share one bucket across
		# all users.
		headers = {"X-Forwarded-For": client_ip} if client_ip else None
		return httpx.AsyncClient(
			base_url=self._settings.frappe_base_url,
			timeout=self._settings.frappe_timeout_seconds,
			cookies=cookies,
			headers=headers,
			follow_redirects=False,
		)

	async def login(
		self,
		usr: str,
		pwd: str,
		otp: str | None = None,
		tmp_id: str | None = None,
		client_ip: str | None = None,
	) -> tuple[str | None, dict]:
		body: dict[str, str] = {"usr": usr, "pwd": pwd}
		# Frappe reads both from form_dict: tmp_id retrieves the credentials it
		# cached on the first leg, otp is checked against them.
		if otp and tmp_id:
			body["otp"] = otp
			body["tmp_id"] = tmp_id

		try:
			async with self._client(client_ip=client_ip) as client:
				response = await client.post(LOGIN_PATH, json=body)
		except httpx.HTTPError as exc:
			raise UpstreamUnavailable() from exc

		# Frappe answers "Invalid login credentials" for an unknown user and for
		# a wrong password alike (auth.py:260 and :271), so neither is named.
		#
		# "User disabled or missing" is different: authenticate() only reaches
		# that branch on the `elif` after `user.is_authenticated` was true
		# (auth.py:268-274), so the password had already verified. Naming it
		# tells a guesser nothing they did not already know.
		if response.status_code in {401, 403}:
			detail = _body(response)
			message = detail.get("message") if isinstance(detail, dict) else None
			text = message.lower() if isinstance(message, str) else ""
			if "disabled" in text:
				raise AccountDisabled()
			if "incomplete login details" in text:
				raise MissingCredentials()
			if "not allowed" in text:
				raise Forbidden("Password sign-in is turned off for this site.")
			raise InvalidCredentials()
		if response.status_code == 429:
			raise RateLimited()
		if response.status_code >= 500:
			raise UpstreamUnavailable()
		if response.status_code != 200:
			raise InvalidRequest("Incomplete login details.")

		parsed = _body(response)
		detail = parsed if isinstance(parsed, dict) else {}

		# A second factor is outstanding: Frappe answers 200 with no session and
		# expects the credentials again alongside the code. Returning this rather
		# than failing is what keeps 2FA from locking everyone out.
		if detail.get("tmp_id") or detail.get("verification"):
			return None, detail

		# Reported whether or not a link came with it. Deciding what to do
		# about a reset with nowhere to go is the service's call, not this
		# layer's, and falling through here would surface it as a 500.
		if detail.get("message") == "Password Reset":
			return None, detail

		sid = response.cookies.get("sid")
		if not sid:
			raise ApiError("Sign-in did not return a session.")
		return sid, detail

	async def session_context(self, sid: str, client_ip: str | None = None) -> dict:
		try:
			async with self._client(sid, client_ip=client_ip) as client:
				response = await client.get(SESSION_PATH)
		except httpx.HTTPError as exc:
			raise UpstreamUnavailable() from exc

		body = _body(response)

		if response.status_code in {401, 403}:
			raise NotAuthenticated()
		if response.status_code >= 500:
			raise UpstreamUnavailable()

		_raise_for_envelope(body)

		envelope = _envelope(body)
		if envelope is None:
			raise ApiError("Unexpected response from the CellOS server.")

		data = envelope.get("data") or {}
		if not data.get("user") or data.get("user") == "Guest":
			raise NotAuthenticated()
		return data

	async def logout(self, sid: str, client_ip: str | None = None) -> None:
		try:
			async with self._client(sid, client_ip=client_ip) as client:
				await client.post(LOGOUT_PATH)
		except httpx.HTTPError:
			# The local cookies are cleared regardless; a stranded Frappe session
			# is better than telling someone the sign-out failed.
			return

	async def request_password_reset(self, user: str, client_ip: str | None = None) -> None:
		try:
			async with self._client(client_ip=client_ip) as client:
				response = await client.post(FORGOT_PASSWORD_PATH, json={"user": user})
		except httpx.HTTPError as exc:
			raise UpstreamUnavailable() from exc

		if response.status_code == 429:
			raise RateLimited()
	async def dashboard(
		self,
		method: str,
		sid: str,
		params: dict[str, Any] | None = None,
		client_ip: str | None = None,
		module: str = "dashboard",
	) -> dict:
		"""Call a whitelisted dashboard method as the signed-in user.

		The session cookie is the callers own, so Frappe applies that users
		roles and the scope rules in `cellos_backend.services.scope`. No admin
		key is involved: this service can read exactly what the person could.
		"""
		try:
			async with self._client(sid, client_ip=client_ip) as client:
				response = await client.get(
					WHITELISTED_METHOD.format(module=module, method=method),
					params=params or {},
				)
		except httpx.HTTPError as exc:
			raise UpstreamUnavailable() from exc

		body = _body(response)

		# Status first, so a Frappe-level rejection that never reached our
		# endpoint decorator is still passed through with the right meaning.
		if response.status_code == 401 or _session_expired(body):
			raise NotAuthenticated()
		if response.status_code == 403:
			raise Forbidden()
		if response.status_code == 429:
			raise RateLimited()
		# Frappe answers 417 for a method it cannot import. Naming it beats a
		# generic 500, which reads as "the server broke" when the real answer
		# is that the app was never installed on this site.
		if response.status_code == 417 or _looks_uninstalled(body):
			raise BackendMissing()
		if response.status_code >= 500:
			raise UpstreamUnavailable()

		_raise_for_dashboard(body)

		envelope = _envelope(body)
		if envelope is None:
			raise ApiError("Unexpected response from the CellOS server.")
		return envelope.get("data") or {}

	async def dashboard_post(
		self,
		method: str,
		sid: str,
		payload: dict[str, Any] | None = None,
		client_ip: str | None = None,
		module: str = "dashboard",
	) -> dict:
		"""Call a whitelisted dashboard write as the signed-in user.

		Same session forwarding as `dashboard`; the body goes as JSON because
		that is what Frappe reads into form_dict for a whitelisted method.
		Frappe applies the users own DocType permissions, so a caller who may
		not create the document gets a 403 back through this path.
		"""
		try:
			async with self._client(sid, client_ip=client_ip) as client:
				response = await client.post(
					WHITELISTED_METHOD.format(module=module, method=method),
					json=payload or {},
				)
		except httpx.HTTPError as exc:
			raise UpstreamUnavailable() from exc

		body = _body(response)

		if response.status_code == 401 or _session_expired(body):
			raise NotAuthenticated()
		if response.status_code == 403:
			raise Forbidden()
		if response.status_code == 429:
			raise RateLimited()
		if response.status_code == 417 or _looks_uninstalled(body):
			raise BackendMissing()
		if response.status_code >= 500:
			raise UpstreamUnavailable()

		_raise_for_dashboard(body)

		envelope = _envelope(body)
		if envelope is None:
			raise ApiError("Unexpected response from the CellOS server.")
		return envelope.get("data") or {}
