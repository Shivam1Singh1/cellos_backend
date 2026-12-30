"""Dashboard services: hospitals, metrics, doctors, patients.

Each function resolves the caller scope first and checks the requested
hospital or doctor against it, then asks `repo` for rows in bulk and shapes
them. No queries here; no rules in `repo`.
"""

from __future__ import annotations

from collections import defaultdict

import frappe

from cellos_backend.domain.pipeline import resolve_pipeline
from cellos_backend.repo import directory as directory_repo
from cellos_backend.repo import patients as patients_repo
from cellos_backend.services.scope import (
	Scope,
	assert_doctor,
	assert_hospital,
	clean_optional_id,
	current_scope,
	visible_hospital_names,
)

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def list_hospitals() -> dict:
	"""Hospitals the caller may see."""
	scope = current_scope()
	hospitals = directory_repo.list_hospitals(visible_hospital_names(scope))

	# The screen hides its Add hospital button on this. Frappe is the authority
	# either way: create_hospital is permission-checked whatever the UI chose
	# to render.
	can_create = may_create_hospital(scope)

	# Only read when the caller could actually open the form this feeds.
	# Hospital Admin has no read permission on Funding Categories here, and
	# fetching it unconditionally made the whole hospital list 403 for the role
	# the screen exists to serve.
	funding = directory_repo.funding_categories() if can_create else []

	return {
		"access": scope.level,
		"total": len(hospitals),
		"items": hospitals,
		"can_create": can_create,
		"funding_categories": funding,
	}


#: Required on the add-hospital form. `custom_hospital_type` is reqd on the
#: DocType itself, so Frappe would reject it anyway; naming it here turns a
#: stack trace into a readable message.
REQUIRED_HOSPITAL_FIELDS = ("customer_name", "custom_hospital_type")

#: A slash cannot travel in a URL path segment: ASGI decodes %2F before
#: routing, so `/hospitals/A%2FB/metrics` never reaches the handler and 404s.
#: Refusing it at creation keeps every hospital reachable by its own id.
FORBIDDEN_NAME_CHARS = ("/",)

HOSPITAL_TYPES = ("Domestic", "International")
CUSTOMER_TYPES = ("Company", "Individual", "Partnership")


def may_create_hospital(scope: Scope | None = None) -> bool:
	"""Whether this caller may add a hospital.

	System Manager and Administrator only. Frappe permission on Customer is NOT
	the rule: several roles carry create on Customer for unrelated reasons -
	Sales User, Store Head, PMO - and on the live site that let an unlinked
	Hospital Admin holding one of them create a hospital. Adding a hospital is
	an administrative act, so it is gated on being an administrator.

	`can_create` in the hospital list calls this same function, so the button
	the UI draws and the rule the endpoint enforces cannot drift apart.
	"""
	scope = scope or current_scope()
	# `level == all` is already exactly "System Manager or Administrator":
	# resolve_access says so, and reading it off the resolved scope keeps one
	# definition of unrestricted instead of a second role test that could drift.
	return not scope.is_restricted


def create_hospital(payload: dict) -> dict:
	"""Create a hospital, i.e. a Customer in the Hospital group.

	The permission check is first, before any validation. A caller who may not
	create a hospital is told exactly that, and is not told - by way of a
	duplicate-name error - whether a given hospital already exists.
	"""
	scope = current_scope()
	if not may_create_hospital(scope):
		raise frappe.PermissionError(
			"Adding a hospital is restricted to System Manager and Administrator (%s)"
			% scope.user
		)

	if not isinstance(payload, dict):
		raise frappe.ValidationError("Expected an object.")

	values = {k: (v.strip() if isinstance(v, str) else v) for k, v in payload.items()}

	missing = [f for f in REQUIRED_HOSPITAL_FIELDS if not values.get(f)]
	if missing:
		raise frappe.ValidationError("Missing required field(s): %s" % ", ".join(missing))

	# Collapse internal runs of whitespace, so what is stored is what was
	# checked for duplicates rather than a near-miss with a double space in it.
	name = " ".join(str(values["customer_name"]).split())
	values["customer_name"] = name

	bad = [c for c in FORBIDDEN_NAME_CHARS if c in name]
	if bad:
		raise frappe.ValidationError(
			"A hospital name cannot contain %s." % " or ".join(bad)
		)

	clash = directory_repo.existing_hospital_names().get(
		directory_repo.normalise_hospital_name(name)
	)
	if clash:
		raise frappe.ValidationError(
			"A hospital called %s already exists (%s)." % (name, clash)
		)

	hospital_type = values.get("custom_hospital_type")
	if hospital_type not in HOSPITAL_TYPES:
		raise frappe.ValidationError(
			"Hospital type must be one of: %s" % ", ".join(HOSPITAL_TYPES)
		)

	customer_type = values.get("customer_type")
	if customer_type and customer_type not in CUSTOMER_TYPES:
		raise frappe.ValidationError(
			"Customer type must be one of: %s" % ", ".join(CUSTOMER_TYPES)
		)

	categories = values.get(directory_repo.FUNDING_FIELD)
	if categories is not None and not isinstance(categories, list):
		raise frappe.ValidationError("Funding categories must be a list.")

	created = directory_repo.create_hospital(values)
	return {
		"id": created["name"],
		"name": created["customer_name"] or created["name"],
	}


def hospital_metrics(hospital: str | None = None) -> dict:
	"""The figures, for one hospital or for everything in scope.

	An *omitted* `hospital` means "all of mine". That is not a wider query: it
	is the scope `current_scope()` already resolved, so a Hospital Admin asking
	for everything gets their own hospitals and nothing else. A *blank* one is
	a malformed request and is refused - see `domain.ids`.

	Patient ids are fetched once and reused for the infusion count rather than
	queried twice, which is what the old page did.
	"""
	scope = current_scope()
	hospital = clean_optional_id(hospital, "hospital")

	if hospital is not None:
		assert_hospital(scope, hospital)
		patient_ids = patients_repo.patient_names(hospital=hospital)
		leukapheresis = patients_repo.count_patients_with_leukapheresis(hospital=hospital)
	else:
		hospitals = visible_hospital_names(scope)
		patient_ids = patients_repo.patient_names(hospitals=hospitals)
		leukapheresis = patients_repo.count_patients_with_leukapheresis(hospitals=hospitals)

	return {
		"hospital": hospital or None,
		"patients": len(patient_ids),
		"leukapheresis": leukapheresis,
		"infusions": patients_repo.count_infusions(patient_ids),
	}


def list_doctors(hospital: str | None = None) -> dict:
	"""Doctors at one hospital, each with their three counts.

	The counts are attributed from three bulk reads - patients, In - Bound,
	Supply Chain - rather than three queries per doctor.

	As with `hospital_metrics`, omitting the hospital asks for everything in
	scope and sending a blank one is refused.
	"""
	scope = current_scope()
	hospital = clean_optional_id(hospital, "hospital")

	if hospital is not None:
		assert_hospital(scope, hospital)
		doctors = directory_repo.list_doctors(hospital)
		patient_rows = patients_repo.patient_rows(hospital=hospital)
	else:
		# Every hospital in scope. `None` from visible_hospital_names means
		# unrestricted; an empty list means an empty scope and matches nothing.
		hospitals = visible_hospital_names(scope)
		doctors = directory_repo.list_doctors_in(hospitals)
		patient_rows = patients_repo.patient_rows(hospitals=hospitals)

	# One read of the patients, bucketed by treating physician.
	by_doctor: dict[str, list[str]] = defaultdict(list)
	for row in patient_rows:
		physician = row.get(patients_repo.PHYSICIAN_FIELD)
		if physician:
			by_doctor[physician].append(row["name"])

	all_patient_ids = [pid for ids in by_doctor.values() for pid in ids]
	owner_of = {pid: doc for doc, ids in by_doctor.items() for pid in ids}

	inbound_by_doctor: dict[str, int] = defaultdict(int)
	for row in patients_repo.inbound_rows(all_patient_ids):
		owner = owner_of.get(row.get("patient"))
		if owner:
			inbound_by_doctor[owner] += 1

	intimation_by_doctor: dict[str, int] = defaultdict(int)
	for row in patients_repo.supply_chain_intimation_rows(all_patient_ids):
		owner = owner_of.get(row.get("patient_id"))
		if owner:
			intimation_by_doctor[owner] += 1

	items = []
	for doctor in doctors:
		name = doctor["name"]
		items.append(
			{
				**doctor,
				"patients": len(by_doctor.get(name, [])),
				"inbound": inbound_by_doctor.get(name, 0),
				"infusion_intimations": intimation_by_doctor.get(name, 0),
			}
		)

	return {"hospital": hospital or None, "total": len(items), "items": items}


def list_patients(doctor: str, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE) -> dict:
	"""One page of a doctor patients, each with its resolved pipeline.

	Validating the doctor is not enough on its own. A physician can be the
	treating doctor for patients at more than one hospital, so the patient
	query is constrained by the caller hospitals as well. Without that, a
	Hospital Admin could read patients at a hospital they have no access to
	just by naming a doctor who works at both.
	"""
	scope = current_scope()
	profile = assert_doctor(scope, doctor)

	# None when unrestricted, otherwise the hospitals this caller may see.
	hospitals = visible_hospital_names(scope)
	page, page_size = _paging(page, page_size)

	# Whole-cohort figures first: the KPIs describe the doctor, not the page.
	cohort_ids = patients_repo.patient_names(doctor=doctor, hospitals=hospitals)
	kpis = {
		"total": len(cohort_ids),
		"clinical_feasible": patients_repo.count_clinically_feasible(
			doctor=doctor, hospitals=hospitals
		),
		"enrolled": patients_repo.count_enrolled(cohort_ids),
		"scheduled": patients_repo.count_scheduled(cohort_ids),
	}

	rows = patients_repo.list_patients_page(
		hospital=None,
		doctor=doctor,
		limit_start=(page - 1) * page_size,
		page_length=page_size,
		hospitals=hospitals,
	)
	page_ids = [row["name"] for row in rows]

	leukapheresis = patients_repo.latest_leukapheresis_dates(page_ids)
	docs = patients_repo.pipeline_docs(page_ids)

	items = [
		{
			"name": row["name"],
			"patient_name": row.get("patient_name"),
			"sex": row.get("sex"),
			"leukapheresis_date": leukapheresis.get(row["name"]),
			"pipeline": resolve_pipeline(docs.get(row["name"], {})),
		}
		for row in rows
	]

	return {
		"doctor": _doctor_block(profile),
		"total": kpis["total"],
		"page": page,
		"page_size": page_size,
		"kpis": kpis,
		"items": items,
	}


def _doctor_block(profile: dict) -> dict:
	"""Identity the patients screen shows in its header."""
	hospital = profile.get("customer")
	display = " ".join(
		part for part in (profile.get("salutation"), profile.get("name1")) if part
	).strip()
	return {
		"id": profile["name"],
		"display_name": display or profile["name"],
		"hospital_id": hospital,
		"hospital_name": directory_repo.get_hospital_name(hospital) if hospital else None,
	}


def _paging(page: int, page_size: int) -> tuple[int, int]:
	"""Clamp paging so a caller cannot ask for every row in one request."""
	try:
		page = int(page or 1)
	except (TypeError, ValueError):
		page = 1
	try:
		page_size = int(page_size or DEFAULT_PAGE_SIZE)
	except (TypeError, ValueError):
		page_size = DEFAULT_PAGE_SIZE

	page = max(page, 1)
	page_size = max(1, min(page_size, MAX_PAGE_SIZE))
	return page, page_size
