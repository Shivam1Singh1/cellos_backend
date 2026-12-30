"""Dashboard Hub passthrough.

Forwards to `cellos_backend.api.v1.hub` with the caller's own Frappe session.
Which cards come back is decided there, by role, not here - this layer only
insists that there is a session at all.

No query string is forwarded because the endpoint upstream takes no
parameters. A caller who appends `?user=` gets it dropped here and rejected
there, so neither layer can be talked into answering for somebody else.
"""

from fastapi import APIRouter

from app.api.deps import ClientIpDep, FrappeClientDep, SessionIdDep
from app.core.exceptions import NotAuthenticated, ok

router = APIRouter(prefix="/dashboards", tags=["dashboards"])


def _require_session(sid: str | None) -> str:
	if not sid:
		raise NotAuthenticated()
	return sid


@router.get("")
async def dashboards(client: FrappeClientDep, sid: SessionIdDep, ip: ClientIpDep) -> dict:
	"""Cards the signed-in user may see, grouped by category."""
	data = await client.dashboard("cards", _require_session(sid), client_ip=ip, module="hub")
	return ok(data)
