import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils.password import get_password_reset_limit

from cellos_backend.api.v1 import endpoint
from cellos_backend.services import auth


@frappe.whitelist(methods=["GET"])
@endpoint
def session():
	return auth.get_session_context()


@frappe.whitelist(allow_guest=True, methods=["POST"])
@endpoint
@rate_limit(limit=get_password_reset_limit, seconds=60 * 60)
def forgot_password(user=None):
	auth.request_password_reset(user)
	return {"message": _(auth.UNIFORM_RESET_MESSAGE)}
