"""Which hospitals the calling user is attached to.

This is the one place `frappe.get_all` is used. Resolving your own scope cannot
go through `get_list`: a Hospital Admin who is not yet permitted to read
Healthcare Professional Profile would get an empty scope and therefore see
nothing, which reads as "no data" rather than "not configured". The queries
here are keyed on the session user and return nothing but hospital names.

The logic mirrors the "Hospital admin login" Server Script
(api_method `get_user_hospitals`), which is where these rules live today, with
one deliberate divergence: **only a submitted record grants access**. The
Server Script accepts a draft facility and places no docstatus condition on a
profile at all, so a half-finished record widens somebody's scope. A draft is
not a decision.

Nothing here raises. A lookup that fails returns an empty list, because the
caller is a scope resolver: "I could not work out your hospitals" must come out
as "no hospitals", never as "no restriction". The real error is logged.
"""

from __future__ import annotations

import frappe

#: The Detail row title the Server Script keys the contact lookup on.
ADMIN_CONTACT_TITLE = "Name of the Administration Point of Contact"

#: Submitted. Draft (0) and cancelled (2) grant nothing.
SUBMITTED = 1


def _log(label: str, exc: Exception) -> None:
	"""Record the real cause without putting it in the caller's answer.

	Deliberately carries the user and the failure only. No patient field is
	read by either lookup, so nothing clinical can reach the Error Log.
	"""
	try:
		frappe.log_error(
			title="CellOS scope lookup failed: %s" % label,
			message="user=%s\n%s" % (frappe.session.user, frappe.get_traceback()),
		)
	except Exception:  # noqa: BLE001
		# Logging must never be the reason a request fails.
		pass


def hospitals_from_profiles(user: str) -> list[str]:
	"""Customers linked to this user through a SUBMITTED profile."""
	try:
		rows = frappe.get_all(
			"Healthcare Professional Profile",
			filters={"user": user, "customer": ["is", "set"], "docstatus": SUBMITTED},
			fields=["customer"],
			limit_page_length=0,
		)
	except Exception as exc:  # noqa: BLE001
		_log("profiles", exc)
		return []
	return [row["customer"] for row in rows if row.get("customer")]


def hospitals_from_facility_contacts(user: str) -> list[str]:
	"""Hospitals naming this user as their administration point of contact.

	A join rather than two round trips, and `docstatus = 1` so neither a draft
	nor a cancelled facility grants access. Email is matched case-insensitively,
	exactly as the Server Script does.
	"""
	try:
		rows = frappe.db.sql(
			"""
			SELECT DISTINCT hf.hospital_name AS hospital
			FROM `tabDetail` d
			INNER JOIN `tabHospital Facility` hf ON hf.name = d.parent
			WHERE d.parenttype = 'Hospital Facility'
			AND d.title = %(title)s
			AND LOWER(d.email) = LOWER(%(user)s)
			AND hf.hospital_name IS NOT NULL
			AND hf.hospital_name != ''
			AND hf.docstatus = %(submitted)s
			""",
			{"title": ADMIN_CONTACT_TITLE, "user": user, "submitted": SUBMITTED},
			as_dict=True,
		)
	except Exception as exc:  # noqa: BLE001
		_log("facility_contacts", exc)
		return []
	return [row["hospital"] for row in rows if row.get("hospital")]
