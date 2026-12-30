"""Evidence for the kanban board. Bulk reads only, permissions never bypassed.

One query per source for the whole cohort, never one per patient: the old page
issued three requests per doctor and more per patient, which is what made it
slow enough to look broken.

Cancelled records (docstatus 2) are excluded everywhere. A cancelled record is
a reversed claim, and treating it as evidence would hold a patient at a stage
they were taken back out of.

Readability is probed rather than assumed. On this site `Doctor` cannot read
CarT Manufacturing at all, so for a doctor the QC / QA / Ready For Dispatch
stages are simply not knowable; the service turns that into "Stage not
available" rather than reporting an earlier stage that would be wrong.
"""

from __future__ import annotations

import frappe

from cellos_backend.repo import ALL_ROWS, chunked, guarded_get_list

#: Every doctype the board reads, in pipeline order.
SOURCES: tuple[str, ...] = (
	"Supply Chain",
	"In - Bound",
	"CarT Manufacturing",
	"Infusion and Post-Infusion Monitoring",
	"Follow Up",
)

#: Which field on each source links back to Patient.
PATIENT_LINK: dict[str, str] = {
	"Supply Chain": "patient_id",
	"In - Bound": "patient",
	"CarT Manufacturing": "patient",
	"Infusion and Post-Infusion Monitoring": "patient",
	"Follow Up": "patient",
}

NOT_CANCELLED = ["docstatus", "!=", 2]


def unreadable_sources() -> frozenset[str]:
	"""Sources this caller may not read.

	`frappe.has_permission` rather than a role list: permissions here are set
	per site in Custom DocPerm, so asking Frappe is the only answer that stays
	true when somebody changes them.
	"""
	return frozenset(dt for dt in SOURCES if not frappe.has_permission(dt, ptype="read"))


def _patients_with_rows(doctype: str, patient_ids: list[str], extra: list | None = None) -> set[str]:
	"""Patients having at least one non-cancelled record of `doctype`."""
	if not patient_ids:
		return set()

	link = PATIENT_LINK[doctype]
	found: set[str] = set()
	for batch in chunked(patient_ids):
		filters: list = [[link, "in", batch], NOT_CANCELLED]
		if extra:
			filters.extend(extra)
		rows = guarded_get_list(
			doctype,
			filters=filters,
			fields=[link],
			limit_page_length=ALL_ROWS,
		)
		found.update(row[link] for row in rows if row.get(link))
	return found


def leukapheresis_done(patient_ids: list[str]) -> set[str]:
	"""Patients whose leukapheresis date has actually passed.

	A future date is a booking, not an event. Three Supply Chain rows on this
	site carry one, so this is not hypothetical: without the bound they would
	be reported as collected.
	"""
	return _patients_with_rows(
		"Supply Chain",
		patient_ids,
		extra=[
			["leukapheresis_date", "is", "set"],
			["leukapheresis_date", "<=", frappe.utils.today()],
		],
	)


def inbound_done(patient_ids: list[str]) -> set[str]:
	return _patients_with_rows("In - Bound", patient_ids)


def infusion_done(patient_ids: list[str]) -> set[str]:
	"""Actual infusions only.

	Supply Chain.infusion_intimation is deliberately not consulted: it is a
	notice that an infusion is planned, and the doctor table counts it under
	its own heading.
	"""
	return _patients_with_rows("Infusion and Post-Infusion Monitoring", patient_ids)


def follow_up_done(patient_ids: list[str]) -> set[str]:
	return _patients_with_rows("Follow Up", patient_ids)


def latest_batch(patient_ids: list[str]) -> dict[str, dict]:
	"""The batch each patient's stage is read from.

	A patient can have several. The one chosen is the most recently modified
	non-cancelled batch, with the document name as a tie-break so the answer is
	stable when two share a timestamp. Ordering is done here, in the query, so
	the choice does not depend on the order rows happen to come back in.

	Most recent rather than furthest-along on purpose: a later batch supersedes
	an earlier one, and picking whichever batch looked best would report
	progress that has since been superseded.
	"""
	if not patient_ids:
		return {}

	chosen: dict[str, dict] = {}
	for batch in chunked(patient_ids):
		rows = guarded_get_list(
			"CarT Manufacturing",
			filters=[["patient", "in", batch], NOT_CANCELLED],
			fields=["name", "patient", "workflow_state", "modified"],
			order_by="modified desc, name desc",
			limit_page_length=ALL_ROWS,
		)
		for row in rows:
			patient = row.get("patient")
			# First row per patient wins: the list is already newest-first.
			if patient and patient not in chosen:
				chosen[patient] = row
	return chosen
