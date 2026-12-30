import frappe

from cellos_backend.api.v1 import endpoint


@frappe.whitelist(allow_guest=True, methods=["GET"])
@endpoint
def ping():
	return {"status": "ok"}
