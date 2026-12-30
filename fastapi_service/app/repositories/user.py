"""Data access for identities and sessions.

The service layer talks to this; only this module knows that the store behind
it happens to be Frappe over HTTP. Swapping in the read-only MariaDB user, once
one exists, means changing this file and nothing above it.
"""

from __future__ import annotations

from app.integrations.frappe_client import FrappeClient
from app.schemas.auth import SessionData


class UserRepository:
	def __init__(self, client: FrappeClient) -> None:
		self._client = client

	async def authenticate(
		self,
		usr: str,
		pwd: str,
		otp: str | None = None,
		tmp_id: str | None = None,
		client_ip: str | None = None,
	) -> tuple[str | None, dict]:
		"""Returns (session id, detail). A null id means sign-in did not complete."""
		return await self._client.login(usr, pwd, otp=otp, tmp_id=tmp_id, client_ip=client_ip)

	async def session_for(self, sid: str, client_ip: str | None = None) -> SessionData:
		context = await self._client.session_context(sid, client_ip=client_ip)
		return SessionData(
			user=context.get("user", ""),
			full_name=context.get("full_name") or context.get("user", ""),
			roles=sorted(context.get("roles") or []),
			# Passed straight through from Frappe, which resolved it with the
			# same rule the dashboard endpoints enforce. Falling back to "none"
			# rather than guessing keeps an older backend from widening anyone.
			access=context.get("access") or "none",
		)

	async def end_session(self, sid: str, client_ip: str | None = None) -> None:
		await self._client.logout(sid, client_ip=client_ip)

	async def request_password_reset(self, user: str, client_ip: str | None = None) -> None:
		await self._client.request_password_reset(user, client_ip=client_ip)
