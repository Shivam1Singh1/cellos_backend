"""Patients, their counts, and the documents hanging off them.

Every definition lives in exactly one function, so "what does this number mean"
has a single answer. The row fetchers are the definition; the `count_*` helpers
are thin wrappers over them, which lets the doctor table attribute the same
rows per doctor without a second, slightly-different query.

Where the old dashboard ran a query per patient (leukapheresis date, each
pipeline form), this fetches a whole page in one query per doctype.
"""

from __future__ import annotations

import frappe

from cellos_backend.domain.forms import FORMS
from cellos_backend.repo import ALL_ROWS, chunked, guarded_get_list

#: Patient custom fields the dashboard keys on. Named here so a rename is a
#: one-line change rather than a search across the service layer.
HOSPITAL_FIELD = "custom_hospital_name_patient_treatment__hospital"
PHYSICIAN_FIELD = "custom_treating_physician_name"
FEASIBILITY_FIELD = "custom_clinical_feasibility"

#: The child table on Patient that carries leukapheresis scheduling.
PATIENT_DETAIL_DOCTYPE = "Patient Details"
LEUKAPHERESIS_DATE_FIELD = "locoforce_date"

#: Value of custom_clinical_feasibility that counts as feasible.
FEASIBLE = "Yes"

PATIENT_FIELDS = ("name", "patient_name", "sex", FEASIBILITY_FIELD)


def _scope_filters(
	hospital: str | None = None,
	doctor: str | None = None,
	hospitals: list[str] | None = None,
) -> list:
	"""Filters for a patient query.

	`hospitals` is the caller access scope and is separate from `hospital`, the
	one being asked about. Both can apply at once. `None` means unrestricted;
	an empty list means an empty scope and must match nothing, which is why it
	is passed through as an `in []` rather than dropped.
	"""
	filters: list = []
	if hospital:
		filters.append([HOSPITAL_FIELD, "=", hospital])
	if hospitals is not None:
		filters.append([HOSPITAL_FIELD, "in", hospitals])
	if doctor:
		filters.append([PHYSICIAN_FIELD, "=", doctor])
	return filters


# --- patients ---------------------------------------------------------------


def patient_rows(
	hospital: str | None = None,
	doctor: str | None = None,
	hospitals: list[str] | None = None,
) -> list[dict]:
	"""Every patient in scope, with the physician link. One query, no paging."""
	return guarded_get_list(
		"Patient",
		filters=_scope_filters(hospital, doctor, hospitals),
		fields=["name", PHYSICIAN_FIELD],
		limit_page_length=ALL_ROWS,
	)


def patient_names(
	hospital: str | None = None,
	doctor: str | None = None,
	hospitals: list[str] | None = None,
) -> list[str]:
	return [row["name"] for row in patient_rows(hospital, doctor, hospitals)]


def list_patients_page(
	hospital: str | None,
	doctor: str | None,
	limit_start: int,
	page_length: int,
	hospitals: list[str] | None = None,
) -> list[dict]:
	"""One page of patients, most recently touched first."""
	return guarded_get_list(
		"Patient",
		filters=_scope_filters(hospital, doctor, hospitals),
		fields=list(PATIENT_FIELDS),
		order_by="modified desc",
		limit_start=limit_start,
		limit_page_length=page_length,
	)


# --- count definitions ------------------------------------------------------


def count_patients(hospital: str | None = None, doctor: str | None = None) -> int:
	"""Card 1 and doctor column 1: how many patients are in scope."""
	return len(patient_rows(hospital, doctor))


def count_patients_with_leukapheresis(
	hospital: str | None = None, hospitals: list[str] | None = None
) -> int:
	"""Card 2: patients with at least one leukapheresis date on file.

	The date lives on the `Patient Details` child table, so this filters across
	the join. Two things bite here:

	* The join emits one row per matching child row, so the same patient can
	  come back more than once and the names must be deduplicated.
	* It joins to `tabPatient`, which drops child rows whose parent Patient no
	  longer exists. That is the correct reading - an orphaned schedule is not
	  a patient - and this site has a good number of them.
	"""
	filters: list = _scope_filters(hospital, hospitals=hospitals)
	filters.append([PATIENT_DETAIL_DOCTYPE, LEUKAPHERESIS_DATE_FIELD, "is", "set"])

	rows = guarded_get_list(
		"Patient",
		filters=filters,
		fields=["name"],
		distinct=True,
		limit_page_length=ALL_ROWS,
	)
	return len({row["name"] for row in rows})


def count_scheduled(patient_ids: list[str]) -> int:
	"""KPI: patients with at least one Slot Booking Form.

	Counted per patient, and a cancelled booking does not count. Drafts do:
	the question is whether a slot has been started, not finalised.
	"""
	rows = _linked_rows(
		"Slot Booking Form",
		"patient_id",
		patient_ids,
		extra_filters=[["docstatus", "!=", 2]],
	)
	return len({r["patient_id"] for r in rows if r.get("patient_id")})


def count_clinically_feasible(
	hospital: str | None = None,
	doctor: str | None = None,
	hospitals: list[str] | None = None,
) -> int:
	"""KPI: patients marked clinically feasible.

	The field is a Select of Yes / No / Feasible with Conditions. Only a plain
	`Yes` counts; "Feasible with Conditions" is a qualified answer and is
	excluded deliberately rather than quietly folded in.
	"""
	filters = _scope_filters(hospital, doctor, hospitals)
	filters.append([FEASIBILITY_FIELD, "=", FEASIBLE])
	rows = guarded_get_list(
		"Patient", filters=filters, fields=["name"], limit_page_length=ALL_ROWS
	)
	return len(rows)


def infusion_rows(patient_ids: list[str]) -> list[dict]:
	"""Card 3: Infusion and Post-Infusion Monitoring records for these patients."""
	return _linked_rows("Infusion and Post-Infusion Monitoring", "patient", patient_ids)


def inbound_rows(patient_ids: list[str]) -> list[dict]:
	"""Doctor column 2: In - Bound records for these patients."""
	return _linked_rows("In - Bound", "patient", patient_ids)


def supply_chain_intimation_rows(patient_ids: list[str]) -> list[dict]:
	"""Doctor column 3: Supply Chain rows carrying an infusion intimation.

	The old dashboard pulled every row and filtered for a non-empty value in
	the browser; the same test is pushed into the query here.
	"""
	return _linked_rows(
		"Supply Chain",
		"patient_id",
		patient_ids,
		extra_filters=[["infusion_intimation", "is", "set"]],
	)


def count_infusions(patient_ids: list[str]) -> int:
	return len(infusion_rows(patient_ids))


def count_inbound(patient_ids: list[str]) -> int:
	return len(inbound_rows(patient_ids))


def count_supply_chain_with_infusion_intimation(patient_ids: list[str]) -> int:
	return len(supply_chain_intimation_rows(patient_ids))


def count_enrolled(patient_ids: list[str]) -> int:
	"""KPI: patients that have a Patient Enrolment Form.

	Counted per patient, not per form, and a cancelled form does not count.
	"""
	rows = _linked_rows(
		"Patient Enrolment Form",
		"microcrispr_patient_id",
		patient_ids,
		extra_filters=[["docstatus", "!=", 2]],
	)
	return len({r["microcrispr_patient_id"] for r in rows if r.get("microcrispr_patient_id")})


def _linked_rows(
	doctype: str,
	patient_field: str,
	patient_ids: list[str],
	extra_filters: list | None = None,
) -> list[dict]:
	"""Rows of `doctype` pointing at any of `patient_ids`, one query per chunk."""
	if not patient_ids:
		return []

	collected: list[dict] = []
	for chunk in chunked(patient_ids):
		filters: list = [[patient_field, "in", chunk]]
		filters.extend(extra_filters or [])
		collected.extend(
			guarded_get_list(
				doctype,
				filters=filters,
				fields=["name", patient_field],
				limit_page_length=ALL_ROWS,
			)
		)
	return collected


# --- bulk fetches for the patients page -------------------------------------


def latest_leukapheresis_dates(patient_ids: list[str]) -> dict[str, str]:
	"""Newest Supply Chain leukapheresis_date per patient.

	The old dashboard asked for `limit 1, order by creation desc` once per
	patient. This asks once for the page and keeps the first row seen per
	patient, which is the same answer in a single round trip.
	"""
	if not patient_ids:
		return {}

	latest: dict[str, str] = {}
	for chunk in chunked(patient_ids):
		rows = guarded_get_list(
			"Supply Chain",
			filters=[["patient_id", "in", chunk]],
			fields=["patient_id", "leukapheresis_date"],
			order_by="creation desc",
			limit_page_length=ALL_ROWS,
		)
		for row in rows:
			pid = row.get("patient_id")
			if pid and pid not in latest and row.get("leukapheresis_date"):
				latest[pid] = row["leukapheresis_date"]
	return latest


def pipeline_docs(patient_ids: list[str]) -> dict[str, dict[str, list[dict]]]:
	"""Every pipeline document for these patients, grouped patient -> form key.

	One query per form regardless of page size, which is the point: the old
	page issued one per patient per form. Rows come back oldest first because
	`resolve_pipeline` reads the last row as the current one.
	"""
	grouped: dict[str, dict[str, list[dict]]] = {pid: {} for pid in patient_ids}
	if not patient_ids:
		return grouped

	for key, form in FORMS.items():
		for chunk in chunked(patient_ids):
			rows = guarded_get_list(
				form.doctype,
				filters=[[form.patient_field, "in", chunk]],
				fields=["name", "docstatus", form.patient_field],
				order_by="creation asc",
				limit_page_length=ALL_ROWS,
			)
			for row in rows:
				pid = row.get(form.patient_field)
				if not pid:
					continue
				grouped.setdefault(pid, {}).setdefault(key, []).append(
					{"name": row["name"], "docstatus": row["docstatus"]}
				)

	return grouped


def count_unassigned() -> int:
	"""Patients on no hospital at all.

	They are invisible to every hospital-scoped view, which is correct - a
	patient with no hospital belongs to none of them - but invisible
	everywhere is how four records on this site came to be overlooked.
	Counted so an administrator can see that they exist; who may ask is the
	service's decision, not this function's.
	"""
	rows = guarded_get_list(
		"Patient",
		filters=[[HOSPITAL_FIELD, "in", ["", None]]],
		fields=["name"],
		limit_page_length=ALL_ROWS,
	)
	return len(rows)
