"""Dashboard Hub endpoint. Read-only.

Thin like the rest of api/v1: whitelist, wrap in the shared `endpoint`
decorator, hand over to a service. No rules here.

Taking no arguments is deliberate rather than incidental. There is nothing a
caller could pass that would change whose cards come back, and `endpoint`
answers 400 for any parameter that does turn up, so a hand-rolled
`?user=someone.else` is rejected before the service is reached.
"""

import frappe

from cellos_backend.api.v1 import endpoint
from cellos_backend.services import hub


@frappe.whitelist(methods=["GET"])
@endpoint
def cards():
	"""Dashboard cards the signed-in user may see, grouped by category."""
	return hub.cards()
