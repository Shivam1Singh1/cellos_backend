import frappe
from frappe import _

from cellos_backend.domain.access import resolve_access

UNIFORM_RESET_MESSAGE = "If that account exists, password reset instructions have been sent."


def get_session_context():
	user = frappe.session.user
	if not user or user == "Guest":
		raise frappe.AuthenticationError(_("Authentication required."))

	row = frappe.db.get_value("User", user, ["full_name", "enabled"], as_dict=True)
	if not row or not row.enabled:
		raise frappe.AuthenticationError(_("Authentication required."))

	roles = sorted(frappe.get_roles(user))

	return {
		"user": user,
		"full_name": row.full_name or user,
		"roles": roles,
		# The resolved scope level - all / hospital_admin / doctor / none.
		# Returned so the SPA route guard can ask "may this account open a
		# clinical screen at all" without shipping a second copy of the role
		# map to the browser, where it could be read or edited. It is a
		# convenience for the UI only: every endpoint re-resolves this
		# server-side and refuses on its own.
		"access": resolve_access(user, roles),
		"csrf_token": frappe.sessions.get_csrf_token(),
	}


def request_password_reset(user_id):
	candidate = (user_id or "").strip()
	if not candidate:
		return

	name = frappe.db.get_value("User", {"name": candidate}, "name")
	if not name or name == "Administrator":
		return

	user = frappe.get_doc("User", name)
	if not user.enabled:
		return

	link = user.reset_password(send_email=False)
	send_reset_instructions(name, link)


def send_reset_instructions(user, link):
	frappe.get_doc("User", user).password_reset_mail(link)
