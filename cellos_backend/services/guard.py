"""Document hooks that stop a caller widening their own scope.

Thin, like the rest of `services`: read the values off the document, ask
`domain.selflink` for the decision, raise if it says no. Every rule lives in
the domain module and is testable without a site.

Wired in hooks.py for validate, before_submit and on_update_after_submit.
All three matter, and submit is treated separately rather than folded into
validate. Under `docstatus = 1` scoping the submit IS the grant, so a draft
that somebody else left behind becomes an escalation the moment the subject
submits it - and at that point nothing about the document has changed, so a
before/after comparison would wave it through.

The scope resolution here deliberately does not call `services.scope.
current_scope()`: that raises for an account with no CellOS access, which
would turn "a Sales User edited a facility" into a crash on a path the
business has not yet decided about.
"""

from __future__ import annotations

import frappe

from cellos_backend.domain import selflink
from cellos_backend.domain.access import resolve_access
from cellos_backend.repo import scope as scope_repo
from cellos_backend.repo.scope import ADMIN_CONTACT_TITLE

#: Shown to the person who tried it. Deliberately explains the rule rather
#: than just refusing: these are legitimate things to want, done the wrong way.
PROFILE_SELF = (
	"You cannot link your own account to a hospital. "
	"Ask a System Manager to create or change this link for you."
)

PROFILE_SUBMIT_SELF = (
	"You cannot submit a profile that links your own account to a hospital. "
	"Ask a System Manager to submit it for you."
)

PROFILE_OUT_OF_SCOPE = (
	"You can only link someone to a hospital you are attached to. "
	"Ask a System Manager to make this link."
)

FACILITY_SELF = (
	"You cannot add your own email as the administration point of contact. "
	"Ask a System Manager to make this change for you."
)

FACILITY_SUBMIT_SELF = (
	"You cannot submit a facility that names your own email as the "
	"administration point of contact. Ask a System Manager to submit it."
)

FACILITY_MOVED = (
	"You cannot move a facility that names you as the administration contact "
	"to a different hospital. Ask a System Manager to make this change."
)


def _caller() -> tuple[str, list[str]]:
	user = frappe.session.user
	return user, frappe.get_roles(user)


def _caller_scope(user: str, roles: list[str]) -> tuple[str, list[str]]:
	"""Access level and hospitals, without raising for an unscoped account."""
	level = resolve_access(user, roles)
	if level not in selflink.SCOPED_LEVELS:
		return level, []

	hospitals = list(scope_repo.hospitals_from_profiles(user))
	if level == "hospital_admin":
		for hospital in scope_repo.hospitals_from_facility_contacts(user):
			if hospital not in hospitals:
				hospitals.append(hospital)
	return level, hospitals


def _previous(doc):
	"""The document as it was before this save, or None on insert."""
	try:
		return doc.get_doc_before_save()
	except Exception:  # noqa: BLE001
		return None


def _rows(doc) -> list[dict]:
	return [
		{"title": row.get("title"), "email": row.get("email")}
		for row in (doc.get("detail") or [])
	]


def guard_profile(doc, method=None) -> None:
	"""Refuse a Healthcare Professional Profile that widens the caller."""
	user, roles = _caller()
	if selflink.is_exempt(user, roles):
		return

	profile_user = doc.get("user")
	customer = doc.get("customer")
	before = _previous(doc)

	# Submitting is the grant, so any self-link is refused here regardless of
	# who drafted it or whether anything changed in this save.
	if method == "before_submit" and selflink.profile_is_self_link(user, profile_user, customer):
		frappe.throw(PROFILE_SUBMIT_SELF, frappe.PermissionError)

	if selflink.profile_link_is_new(
		caller=user,
		profile_user=profile_user,
		profile_customer=customer,
		previous_user=before.get("user") if before else None,
		previous_customer=before.get("customer") if before else None,
	):
		frappe.throw(PROFILE_SELF, frappe.PermissionError)

	# Linking anybody - not only yourself - is bounded by your own hospitals.
	level, hospitals = _caller_scope(user, roles)
	if selflink.link_is_outside_scope(level, hospitals, customer):
		frappe.throw(PROFILE_OUT_OF_SCOPE, frappe.PermissionError)


def guard_facility(doc, method=None) -> None:
	"""Refuse a Hospital Facility change that attaches the caller."""
	user, roles = _caller()
	if selflink.is_exempt(user, roles):
		return

	rows = _rows(doc)
	before = _previous(doc)
	previous_rows = (
		[
			{"title": row.get("title"), "email": row.get("email")}
			for row in (before.get("detail") or [])
		]
		if before
		else []
	)

	if method == "before_submit" and selflink.facility_names_caller(
		user, rows, ADMIN_CONTACT_TITLE
	):
		frappe.throw(FACILITY_SUBMIT_SELF, frappe.PermissionError)

	if selflink.facility_adds_self_contact(user, rows, previous_rows, ADMIN_CONTACT_TITLE):
		frappe.throw(FACILITY_SELF, frappe.PermissionError)

	if selflink.facility_moves_caller_hospital(
		caller=user,
		rows=rows,
		title=ADMIN_CONTACT_TITLE,
		hospital=doc.get("hospital_name"),
		previous_hospital=before.get("hospital_name") if before else None,
	):
		frappe.throw(FACILITY_MOVED, frappe.PermissionError)
