"""Evidence for one patient's journey, with the date each stage was reached.

The board asks "has this happened"; the journey asks "when, and from which
record". Same sources, same cancelled-record rule, one query each.

The old page issued six requests per patient and read the infusion date off
`Supply Chain.infusion_intimation` - a notice that an infusion is planned, not
one that happened. That is not repeated here: the infusion date comes from an
actual Infusion and Post-Infusion Monitoring record or it is absent.
"""

from __future__ import annotations

import frappe

from cellos_backend.repo import ALL_ROWS, guarded_get_list
from cellos_backend.repo.patients import HOSPITAL_FIELD

NOT_CANCELLED = ["docstatus", "!=", 2]


def patient_hospital(patient: str) -> str | None:
	"""The hospital a patient belongs to, for the scope check.

	`frappe.db.get_value` rather than a permitted read: the caller may not be
	allowed to read Patient at all, and the question being asked - "may I see
	this patient" - has to be answerable before that is decided. Only the
	hospital link is returned, never a clinical field.
	"""
	return frappe.db.get_value("Patient", patient, HOSPITAL_FIELD)


def patient_header(patient: str) -> dict | None:
	"""The few identity fields the journey header shows, and nothing else."""
	rows = guarded_get_list(
		"Patient",
		filters=[["name", "=", patient]],
		fields=["name", "patient_name", "sex", HOSPITAL_FIELD],
		limit_page_length=1,
	)
	if not rows:
		return None
	row = rows[0]
	return {
		"name": row["name"],
		"patient_name": row.get("patient_name"),
		"sex": row.get("sex"),
		"hospital": row.get(HOSPITAL_FIELD),
	}


def _latest(doctype: str, link: str, patient: str, fields: list[str]) -> dict | None:
	"""Most recent non-cancelled record of `doctype` for this patient."""
	rows = guarded_get_list(
		doctype,
		filters=[[link, "=", patient], NOT_CANCELLED],
		fields=fields,
		order_by="creation desc, name desc",
		limit_page_length=1,
	)
	return rows[0] if rows else None


def leukapheresis(patient: str) -> dict | None:
	"""The Supply Chain row carrying a leukapheresis date that has passed.

	Ordered by the date itself rather than by creation: the event date is what
	the journey reports, so the most recent *collection* is the right one, not
	the most recently typed row.
	"""
	rows = guarded_get_list(
		"Supply Chain",
		filters=[
			["patient_id", "=", patient],
			NOT_CANCELLED,
			["leukapheresis_date", "is", "set"],
			["leukapheresis_date", "<=", frappe.utils.today()],
		],
		fields=["name", "leukapheresis_date"],
		order_by="leukapheresis_date desc, name desc",
		limit_page_length=1,
	)
	return rows[0] if rows else None


def inbound(patient: str) -> dict | None:
	return _latest("In - Bound", "patient", patient, ["name", "creation"])


def manufacturing(patient: str) -> dict | None:
	"""The batch the stage is read from: most recently modified, not created.

	Matches the board, which picks the latest valid batch, so the two screens
	cannot disagree about where a patient is.
	"""
	rows = guarded_get_list(
		"CarT Manufacturing",
		filters=[["patient", "=", patient], NOT_CANCELLED],
		fields=["name", "workflow_state", "creation", "modified"],
		order_by="modified desc, name desc",
		limit_page_length=1,
	)
	return rows[0] if rows else None


def infusion(patient: str) -> dict | None:
	return _latest(
		"Infusion and Post-Infusion Monitoring", "patient", patient, ["name", "creation"]
	)


def follow_up(patient: str) -> dict | None:
	return _latest("Follow Up", "patient", patient, ["name", "creation"])


def follow_up_count(patient: str) -> int:
	"""How many follow-ups exist; the journey shows the latest but says so."""
	rows = guarded_get_list(
		"Follow Up",
		filters=[["patient", "=", patient], NOT_CANCELLED],
		fields=["name"],
		limit_page_length=ALL_ROWS,
	)
	return len(rows)
