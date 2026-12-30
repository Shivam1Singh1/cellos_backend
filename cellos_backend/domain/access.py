"""Access scope from identity.

Pure Python: no frappe, no database. Returns a scope label; applying it to a
query is the callers job, deliberately kept out of here.
"""

from __future__ import annotations

from collections.abc import Iterable

ACCESS_ALL = "all"
ACCESS_HOSPITAL_ADMIN = "hospital_admin"
ACCESS_DOCTOR = "doctor"
ACCESS_NONE = "none"

#: Roles that see every hospital rather than only the ones they are attached to.
#:
#: Deliberately only System Manager, with Administrator covered as a user
#: below. This is patient data: being broad in one part of the product is not a
#: reason to be broad here.
#:
#: PMO used to be in this set, on the grounds that the old PMO page listed every
#: hospital unconditionally. It was removed because that conflated two different
#: questions. `resolve_access` is consulted by the hospital dashboard only - the
#: PMO portfolio goes through `services.pmo.require_pmo` and never calls this -
#: so the portfolio keeps its own portfolio-wide rule while PMO loses the
#: unrestricted view of *patient* data it was never separately granted.
#:
#: Consequence worth knowing: a PMO account that holds no other CellOS role now
#: gets 403 from the hospital endpoints, and the many accounts here holding both
#: PMO and Hospital Admin are now limited to their own hospitals.
UNRESTRICTED_ROLES = frozenset({"System Manager"})

#: Accounts that are unrestricted whatever roles they carry.
UNRESTRICTED_USERS = frozenset({"Administrator"})

#: Roles allowed on the PMO dashboard. `Projects Manager` is kept alongside
#: `PMO` because the old `roleRoutes` in cellos.js mapped that one to
#: /pmo-dashboard, and 25 accounts hold it without holding PMO.
PMO_ROLES = frozenset({"PMO", "Projects Manager", "System Manager"})



def resolve_access(user: str | None, roles: Iterable[str] | None) -> str:
	"""Widest scope the caller holds.

	Checked in priority order, so someone who is both a System Manager and a
	Doctor gets "all" rather than the narrower doctor scope. Anyone with no
	recognised role gets "none" rather than an open scope: an unknown caller
	must see nothing, not everything.
	"""
	held = set(roles or ())

	if user in UNRESTRICTED_USERS or held & UNRESTRICTED_ROLES:
		return ACCESS_ALL
	if "Hospital Admin" in held:
		return ACCESS_HOSPITAL_ADMIN
	if "Doctor" in held:
		return ACCESS_DOCTOR
	return ACCESS_NONE


def is_pmo(roles: Iterable[str] | None) -> bool:
	"""Whether the caller may use the PMO screens.

	Separate from `resolve_access`: being unrestricted is not the same as being
	programme office. A System Manager is unrestricted and can reach the PMO
	dashboard too, but a plain Hospital Admin must not, even though both are
	signed in and both can read hospitals.
	"""
	held = set(roles or ())
	return bool(held & PMO_ROLES)

