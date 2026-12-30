"""Dashboard Hub service: whose cards, decided from the session.

The identity is `frappe.session.user` and nothing else. The endpoint above
takes no parameters at all, so there is no username and no role list a caller
could supply even by accident, and roles are read with `frappe.get_roles` for
that user rather than trusted from anywhere.

No repo call: the card list is static data in `domain.hub`, so there is nothing
to query. That is also why this service can be exercised without a site.
"""

from __future__ import annotations

import frappe

from cellos_backend.domain import hub


def cards() -> dict:
	"""Cards the signed-in user may see, grouped by category.

	A guest raises `AuthenticationError`, which the shared `endpoint` decorator
	turns into 401. A signed-in caller whose roles match nothing gets an empty
	`categories` list rather than a 403: they are who they say they are, they
	simply have no dashboards. Those are different answers and the screen shows
	different things for them - sign in again, versus ask for access.
	"""
	user = frappe.session.user
	if not user or user == "Guest":
		# Not translated, and not meant for a caller: `endpoint` substitutes its
		# own 401 message. Keeping it a plain string is what lets this service be
		# tested without a bench, which is the same reason `services.scope` does.
		raise frappe.AuthenticationError("Authentication required for the dashboard hub.")

	roles = frappe.get_roles(user)
	allowed = hub.cards_for(user, roles)

	return {
		"user": user,
		"access": hub.ACCESS_ALL if hub.is_unrestricted(user, roles) else hub.ACCESS_ROLES,
		"total": len(allowed),
		"categories": hub.group_by_category(allowed),
	}
