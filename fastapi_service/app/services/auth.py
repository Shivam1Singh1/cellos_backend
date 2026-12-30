from typing import Literal

from pydantic import BaseModel

from app.core.exceptions import MissingCredentials, NotAuthenticated, PasswordExpired
from app.repositories.user import UserRepository
from app.schemas.auth import SessionData

UNIFORM_RESET_MESSAGE = "If that account exists, password reset instructions have been sent."


class LoginOutcome(BaseModel):
	status: Literal["authenticated", "password_reset_required", "two_factor_required"]
	sid: str | None = None
	session: SessionData | None = None
	reset_url: str | None = None
	tmp_id: str | None = None
	prompt: str | None = None


class AuthService:
	def __init__(self, users: UserRepository) -> None:
		self._users = users

	async def login(
		self,
		usr: str,
		pwd: str,
		otp: str | None = None,
		tmp_id: str | None = None,
		client_ip: str | None = None,
	) -> LoginOutcome:
		# Caught here rather than in the schema so the screen is told which
		# fields are missing instead of getting a validation complaint. Also
		# saves a pointless round trip to Frappe.
		if not usr.strip() or not pwd:
			raise MissingCredentials()

		# A failed sign-in raises InvalidCredentials from the repository and is
		# deliberately not refined into "no such user" / "wrong password":
		# answering differently would make this a way to test which accounts
		# exist. Frappe itself gives one message for both (auth.py:260, :271).
		sid, detail = await self._users.authenticate(
			usr, pwd, otp=otp, tmp_id=tmp_id, client_ip=client_ip
		)

		if sid is None and (detail.get("tmp_id") or detail.get("verification")):
			verification = detail.get("verification") or {}
			method = verification.get("method") or "your second factor"
			return LoginOutcome(
				status="two_factor_required",
				tmp_id=detail.get("tmp_id"),
				prompt=verification.get("prompt") or f"Enter the verification code sent via {method}.",
			)

		if sid is None:
			reset_url = detail.get("redirect_to")
			# Frappe normally hands back a one-time link. Without one there is
			# nowhere to send the person, so say so rather than returning a
			# success-shaped body with a null link in it.
			if not reset_url:
				raise PasswordExpired()
			return LoginOutcome(status="password_reset_required", reset_url=reset_url)

		session = await self._users.session_for(sid, client_ip=client_ip)
		return LoginOutcome(status="authenticated", sid=sid, session=session)

	async def session(self, sid: str | None, client_ip: str | None = None) -> SessionData:
		if not sid:
			raise NotAuthenticated()
		return await self._users.session_for(sid, client_ip=client_ip)

	async def logout(self, sid: str | None, client_ip: str | None = None) -> None:
		if sid:
			await self._users.end_session(sid, client_ip=client_ip)

	async def forgot_password(self, user: str, client_ip: str | None = None) -> str:
		"""Always answers the same, whether or not the account exists."""
		await self._users.request_password_reset(user, client_ip=client_ip)
		return UNIFORM_RESET_MESSAGE
