"""PMO dashboard services.

Access is a role question, not a scope one. `domain.pmo.may_open_pmo` says
whether the caller belongs on this screen at all; there is deliberately no
hospital scoping here, because the portfolio is portfolio-wide by definition -
exactly as the old page was, which listed every hospital with no scope filter
whatsoever.

Nothing in this module returns patient-level data. The only patient figure is
a count per hospital, which is what the Total Patients card needs.
"""

from __future__ import annotations

import frappe

from cellos_backend.domain.pmo import (
	ADDRESS_FIELDS,
	DASH,
	HOSPITAL_FIELDS,
	RejectedField,
	join_branch,
	may_open_pmo,
	or_dash,
	resolve_subtype,
	take_allowed,
	validate_address,
	validate_hospital,
	DOCTOR_FIELDS,
	normalise_doctor_name,
	rebuild_hospital_address,
	validate_doctor,
)
from cellos_backend.repo import directory as directory_repo
from cellos_backend.repo import pmo as pmo_repo
from cellos_backend.services.scope import clean_required_id

#: Longest search term accepted. Long enough for any real id, short enough that
#: a pasted blob cannot become a `LIKE %...%` over the whole table.
MAX_TERM = 140


def require_pmo() -> str:
	"""Refuse anyone who is not PMO or System Manager. Returns the caller.

	Enforced here, on the server, so the route guard in the SPA is a
	convenience rather than the control: a caller who reaches the endpoint by
	any other means is refused the same way.
	"""
	user = frappe.session.user
	if not user or user == "Guest":
		raise frappe.AuthenticationError("Authentication required for the PMO dashboard.")

	roles = frappe.get_roles(user)
	if not may_open_pmo(roles):
		raise frappe.PermissionError(
			"The PMO dashboard is not available to %s (roles: %s)"
			% (user, ", ".join(sorted(roles)) or "no roles")
		)
	return user


def _clean_term(value: object) -> str:
	"""A usable search term, or empty. Never raises on odd input."""
	if value is None:
		return ""
	text = str(value).strip()
	if len(text) > MAX_TERM:
		raise frappe.ValidationError("Search term is too long.")
	return text


def may_create_hospital() -> bool:
	"""Whether this caller could actually create a hospital.

	Two conditions, matching what `services.dashboard.create_hospital` really
	enforces. That endpoint resolves a hospital-dashboard scope first, and a
	PMO-only account has none, so it answers 403 - measured, not assumed. The
	accounts that do get through are System Manager and Administrator.

	Reporting Frappe's bare `has_permission` was wrong: PMO holds create on
	Customer, so the button appeared for people the create endpoint would then
	refuse. Both conditions are required, so the button is only offered when
	pressing it would work.
	"""
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	allowed = user == "Administrator" or "System Manager" in roles
	return allowed and directory_repo.can_create_hospital()


def portfolio() -> dict:
	"""The whole PMO grid plus its figures, in one call.

	The old page needed 45 requests to render this: the hospital list, a second
	identical list for the accreditation flag, one Address lookup per hospital
	inside a `forEach`, and a patient count. This is four queries whatever the
	portfolio size.

	Each row carries its own patient count so the screen's Total Patients card
	can follow the filters. The old card could not: it counted across every
	hospital while the Total Hospital card counted the filtered rows, so the
	two disagreed the moment anything was typed.
	"""
	require_pmo()

	hospitals = pmo_repo.hospital_rows()
	ids = [row["name"] for row in hospitals]

	addresses = pmo_repo.addresses_for(ids)
	accredited = pmo_repo.accredited_hospitals()
	patient_counts = pmo_repo.patient_counts_by_hospital(ids)

	items = []
	for row in hospitals:
		address = addresses.get(row["name"], {})
		items.append(
			{
				"id": row["name"],
				"name": row.get("customer_name") or row["name"],
				"branch": join_branch(
					row.get("custom_hospital_branch"), row.get("custom_hospital_address")
				),
				"hospital_type": or_dash(row.get("custom_hospital_type")),
				# The old Zone column read `custom_region`, which is not a field
				# on Customer, so it was always a dash. Carried as a dash rather
				# than silently dropped, so the column still lines up.
				"zone": DASH,
				# Address wins when there is one; the Customer fields are the
				# fallback, which is what the old page settled on.
				"city": or_dash(address.get("city") or row.get("custom_hospital_branch")),
				"district": or_dash(row.get("custom_district")),
				"state": or_dash(address.get("state") or row.get("custom_stateprovince")),
				"pincode": or_dash(address.get("pincode") or row.get("custom_postal_code")),
				"country": or_dash(address.get("country")),
				"subtype": resolve_subtype(
					row.get("custom_hospital_subtype"),
					row.get("custom_public_subtype"),
					row.get("custom_private_subtype"),
				),
				"accredited": row["name"] in accredited,
				"patients": patient_counts.get(row["name"], 0),
			}
		)

	return {
		"total_hospitals": len(items),
		"total_patients": sum(patient_counts.get(i, 0) for i in ids),
		"items": items,
		# The screen hides its Add Hospital button on this. Frappe is the
		# authority either way: creation is permission-checked wherever it is
		# attempted, whatever the UI chose to render.
		"can_create": may_create_hospital(),
		# The existing AddHospitalDialog needs these to render its checkboxes.
		# Supplied here so that component can be reused unchanged.
		"funding_categories": directory_repo.funding_categories(),
	}


def hospital_search(patient_id=None, doctor=None) -> dict:
	"""Hospital ids matching a patient id and/or a doctor name.

	Two lookups the browser cannot do for itself, because neither Patient nor
	Healthcare Professional Profile is shipped to it. Returns ids only - no
	patient and no doctor record crosses this boundary.

	Both terms given means both must match, which is the intersection. The old
	page could not combine them: its Patient-Id branch returned before the
	doctor branch was ever reached.
	"""
	require_pmo()

	patient_term = _clean_term(patient_id)
	doctor_term = _clean_term(doctor)

	if not patient_term and not doctor_term:
		raise frappe.ValidationError("Give a patient id or a doctor name to search for.")

	matched: set[str] | None = None
	if patient_term:
		matched = pmo_repo.hospitals_for_patient(patient_term)
	if doctor_term:
		found = pmo_repo.hospitals_for_doctor(doctor_term)
		matched = found if matched is None else (matched & found)

	return {
		"patient_id": patient_term,
		"doctor": doctor_term,
		"hospital_ids": sorted(matched or set()),
	}


#: Facility field -> the tag the old View modal printed for it.
FACILITY_TAGS = (
	("does_the_hospital_have_a_bmt_unit", "BMT Unit"),
	("does_the_hospital_have_a_functional_icu", "ICU"),
	("prior_experience_in_administering_car_t_cell_therapy", "CAR-T Exp"),
	("24hour_pharmacy_with_access_to_medications", "24hr Pharmacy"),
	("pharmacy_with_prompt_access_to_medications_adequate", "CRS Meds"),
	("does_the_hospital_have_refrigerator_with_a_temperature_monitor", "-120°C Freezer"),
)


def _assert_hospital_exists(hospital: str) -> str:
	"""A hospital id the caller actually named, checked against the data.

	The id arrives from the client, so it is never trusted: an unknown id and
	one that is not a hospital are refused identically, which keeps this from
	being a way to probe what exists.
	"""
	# Same normaliser every other endpoint uses, so a blank or whitespace-only
	# id is refused identically here and on the hospital dashboard. Length is
	# still bounded by `_clean_term` for search terms, which this is not.
	hospital = clean_required_id(hospital, "hospital")

	name = pmo_repo.hospital_display_name(hospital)
	if not name:
		raise frappe.ValidationError("No such hospital.")
	return name


def hospital_detail(hospital) -> dict:
	"""The View panel: facility tags and the gap-analysis summary.

	Gap Analysis is granted to Sales User and System Manager only on this
	site, so a PMO-only caller cannot read it. That is reported as
	`available: false` rather than failing the panel, because the facility
	half is perfectly readable and refusing both would hide data the caller is
	entitled to.
	"""
	require_pmo()
	display_name = _assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	facility = pmo_repo.facility_for(hospital)
	tags = [
		{"label": label, "has": (facility or {}).get(field) == "Yes"}
		for field, label in FACILITY_TAGS
	]

	# Permission is the server's answer, not something to pre-empt by role.
	try:
		gap_rows = pmo_repo.gap_analysis_rows(hospital)
		gap = {
			"available": True,
			"count": len(gap_rows),
			# docstatus 1 is submitted, which the old modal treated as read-only.
			"submitted": bool(gap_rows and gap_rows[0].get("docstatus") == 1),
		}
	except frappe.PermissionError:
		gap = {"available": False, "count": None, "submitted": None}

	return {
		"id": hospital,
		"name": display_name,
		"facility": {
			"exists": facility is not None,
			"id": (facility or {}).get("name"),
			"tags": tags,
			"count": 1 if facility else 0,
		},
		"gap_analysis": gap,
		"accreditation": {
			"accredited": bool((facility or {}).get(pmo_repo.ACCREDITATION_FIELD)),
			"body": or_dash((facility or {}).get(pmo_repo.ACCREDITATION_FIELD)),
		},
	}


def doctors(hospital) -> dict:
	"""Doctors at one hospital, each with three counts. Counts only.

	No patient record crosses this boundary: the patient ids are read to
	attribute the counts and are not returned.

	Four queries for the whole table however many doctors there are. The old
	modal issued four *per doctor*, two of which were the same query.
	"""
	require_pmo()
	display_name = _assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	rows = pmo_repo.doctors_at(hospital)
	doctor_ids = [row["name"] for row in rows]

	by_doctor = pmo_repo.patient_ids_by_doctor(doctor_ids)
	all_patient_ids = [pid for ids in by_doctor.values() for pid in ids]

	inbound = pmo_repo.inbound_counts(all_patient_ids)

	# CarT Manufacturing is not granted to PMO on this site. The column is
	# reported as unavailable rather than silently shown as zero, which would
	# read as "no infusions" instead of "not permitted to know".
	try:
		infusions = pmo_repo.infusion_counts(all_patient_ids)
		infusions_available = True
	except frappe.PermissionError:
		infusions = {}
		infusions_available = False

	items = []
	for row in rows:
		patient_ids = by_doctor.get(row["name"], [])
		display = " ".join(
			part for part in (row.get("salutation"), row.get("name1")) if part
		).strip()
		items.append(
			{
				"id": row["name"],
				"display_name": display or row["name"],
				"qualification": or_dash(row.get("qualification")),
				"experience_years": row.get("experience_in_years") or None,
				"patients": len(patient_ids),
				"inbound": sum(inbound.get(pid, 0) for pid in patient_ids),
				"infusions": (
					sum(infusions.get(pid, 0) for pid in patient_ids)
					if infusions_available
					else None
				),
			}
		)

	return {
		"hospital": hospital,
		"hospital_name": display_name,
		"total": len(items),
		"infusions_available": infusions_available,
		"items": items,
	}


def accreditation_letter_meta(hospital) -> dict:
	"""Whether an accreditation letter may be produced for this hospital.

	Checked on the server before anything is rendered, so the PDF route can
	refuse without touching the print engine. Returns no file path: the letter
	is streamed through this service, never linked to directly.
	"""
	require_pmo()
	display_name = _assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	facility = pmo_repo.facility_for(hospital)
	body = (facility or {}).get(pmo_repo.ACCREDITATION_FIELD)

	return {
		"id": hospital,
		"name": display_name,
		"available": bool(body),
		"body": or_dash(body),
		# Mirrors the old filename, which stripped anything not alphanumeric.
		"filename": "Accreditation_Letter_%s.pdf"
		% "_".join("".join(c if c.isalnum() else " " for c in display_name).split()),
	}


# --- writes -----------------------------------------------------------------


class StaleRecord(frappe.ValidationError):
	"""The record changed after the form was opened.

	Its own class so the API layer can answer 409 rather than folding it into
	the 400 that every other validation failure gets. A 400 would invite the
	person to fix their input; the fix here is to reload.
	"""


def _require_fresh(sent: object, current: object, what: str) -> None:
	"""Refuse a save built on a stale copy of the record.

	Compared as strings because the timestamp makes a round trip through JSON.
	A missing `modified` is refused too: without it there is nothing to check,
	and silently allowing the write would make the guard optional.
	"""
	if not sent:
		raise StaleRecord(
			"This form did not carry a version for the %s, so it cannot be saved "
			"safely. Please reload." % what
		)
	if str(sent).strip() != str(current).strip():
		raise StaleRecord(
			"This %s was changed by someone else after you opened it. "
			"Please reload and try again." % what
		)


def _hospital_addresses(hospital: str) -> list[dict]:
	"""Addresses for one hospital, each annotated with its other links."""
	out = []
	for row in pmo_repo.addresses_for_hospital(hospital):
		links = pmo_repo.address_links(row["name"])
		others = [
			{"doctype": link["link_doctype"], "name": link["link_name"]}
			for link in links
			if not (link["link_doctype"] == "Customer" and link["link_name"] == hospital)
		]
		out.append(
			{
				**{k: row.get(k) for k in pmo_repo.ADDRESS_READ_FIELDS},
				"shared_with": others,
				"shared": bool(others),
			}
		)
	return out


def hospital_for_edit(hospital) -> dict:
	"""Everything the two forms need, including the version stamps.

	`modified` is returned separately for the Customer and for each Address,
	because they are independent records: editing one must not be refused
	because the other moved.
	"""
	require_pmo()
	_assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	customer = pmo_repo.customer_for_edit(hospital)
	if not customer:
		raise frappe.ValidationError("No such hospital.")

	return {
		"id": hospital,
		"customer": {
			"modified": customer.get("modified"),
			"values": {f: customer.get(f) for f in HOSPITAL_FIELDS},
			# Shown, never written: it is outside the allow-list.
			"readonly": {
				"name": customer["name"],
				"custom_hospital_id_uhid": customer.get("custom_hospital_id_uhid"),
			},
		},
		# The derived field, so the form can warn before a save rewrites it.
		# Not editable; `custom_hospital_address` is absent from HOSPITAL_FIELDS.
		"derived_address": {
			"stored": customer.get("custom_hospital_address") or "",
			"rebuilt": rebuild_hospital_address(customer),
		},
		"addresses": _hospital_addresses(hospital),
		"editable_fields": {
			"customer": list(HOSPITAL_FIELDS),
			"address": list(ADDRESS_FIELDS),
		},
	}


def update_hospital(hospital=None, values=None, modified=None) -> dict:
	"""Write the basic-info form.

	Frappe's own permission on Customer applies on top of the PMO role check:
	a caller who may open this screen but may not write Customer is refused by
	`doc.save()`, which is the behaviour we want and the reason nothing here
	passes `ignore_permissions`.
	"""
	require_pmo()
	_assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	current = pmo_repo.customer_for_edit(hospital)
	if not current:
		raise frappe.ValidationError("No such hospital.")
	_require_fresh(modified, current.get("modified"), "hospital")

	try:
		clean = take_allowed(values or {}, HOSPITAL_FIELDS)
		clean = validate_hospital(clean)
	except RejectedField as exc:
		raise frappe.ValidationError(str(exc))
	except ValueError as exc:
		raise frappe.ValidationError(str(exc))

	if not clean:
		raise frappe.ValidationError("Nothing to save.")

	new_modified = pmo_repo.update_customer(hospital, clean)
	return {"id": hospital, "modified": new_modified, "fields": sorted(clean)}


def _address_of(hospital: str, address: str) -> dict:
	"""The address, proven to belong to this hospital.

	The id comes from the client, so membership is checked against the link
	table rather than assumed. An address belonging to another hospital is
	refused exactly as an unknown one is, so this cannot be used to discover
	which addresses exist.
	"""
	address = _clean_term(address)
	if not address:
		raise frappe.ValidationError("An address is required.")

	for row in _hospital_addresses(hospital):
		if row["name"] == address:
			return row
	raise frappe.PermissionError(
		"Address %s does not belong to hospital %s" % (address, hospital)
	)


def create_hospital_address(hospital=None, values=None, request_id=None) -> dict:
	"""Add an address to a hospital."""
	require_pmo()
	title = _assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	try:
		clean = take_allowed(values or {}, ADDRESS_FIELDS)
		clean = validate_address(clean, creating=True)
	except RejectedField as exc:
		raise frappe.ValidationError(str(exc))
	except ValueError as exc:
		raise frappe.ValidationError(str(exc))

	_claim_request("address", request_id)

	created = pmo_repo.create_address(hospital, title, clean)
	return {"id": created["name"], "modified": created["modified"], "hospital": hospital}


def update_hospital_address(
	hospital=None, address=None, values=None, modified=None, confirm_shared=None
) -> dict:
	"""Edit an address that belongs to a hospital.

	An address attached to other records is refused unless the caller has seen
	the warning and said so. Saving it silently would change a record for
	whoever else is pointing at it, from a screen that only names one hospital.
	"""
	require_pmo()
	_assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	current = _address_of(hospital, address)
	_require_fresh(modified, current.get("modified"), "address")

	if current["shared"] and confirm_shared not in (1, "1", True, "true", "True"):
		where = ", ".join("%s %s" % (o["doctype"], o["name"]) for o in current["shared_with"])
		raise frappe.ValidationError(
			"This address is also linked to %s. Saving it changes that record too. "
			"Confirm to continue." % where
		)

	try:
		clean = take_allowed(values or {}, ADDRESS_FIELDS)
		clean = validate_address(clean, creating=False)
	except RejectedField as exc:
		raise frappe.ValidationError(str(exc))
	except ValueError as exc:
		raise frappe.ValidationError(str(exc))

	if not clean:
		raise frappe.ValidationError("Nothing to save.")

	new_modified = pmo_repo.update_address(current["name"], clean)
	return {
		"id": current["name"],
		"hospital": hospital,
		"modified": new_modified,
		"fields": sorted(clean),
		"was_shared": current["shared"],
	}


# --- once-only guard --------------------------------------------------------

#: How long a submitted request id is remembered. Long enough to cover a
#: double click and a retry on a slow connection, short enough that the key
#: space stays small.
REQUEST_ID_TTL_SECONDS = 300


def _claim_request(kind: str, request_id) -> None:
	"""Refuse a request id that has already been used.

	A create has no `modified` stamp to collide on, so two quick clicks would
	otherwise make two records. The browser also guards against this, but a
	disabled button is not a rule: a retry, a double-submit on a slow link or
	a hand-rolled call all reach here.

	Atomic: Redis SETNX either claims the key or reports it was already taken.
	A read-then-write would let two simultaneous requests both pass.
	"""
	token = _clean_term(request_id)
	if not token:
		raise frappe.ValidationError(
			"This form did not carry a request id, so it cannot be submitted safely."
		)

	key = "cellos:pmo:%s:%s" % (kind, token)
	claimed = frappe.cache.set(key, b"1", ex=REQUEST_ID_TTL_SECONDS, nx=True)
	if not claimed:
		raise StaleRecord(
			"This form has already been submitted. Reload to see the saved record."
		)


def create_doctor(hospital=None, values=None, confirm_duplicate=None, request_id=None) -> dict:
	"""Add a doctor to a hospital, as a draft.

	The hospital comes from the verified record, not the request. A name that
	already exists at the same hospital is reported rather than blocked - the
	old page had no check at all and four duplicate groups exist today - but
	it has to be acknowledged before the record is written.
	"""
	require_pmo()
	_assert_hospital_exists(hospital)
	hospital = str(hospital).strip()

	try:
		clean = take_allowed(values or {}, DOCTOR_FIELDS)
		clean = validate_doctor(clean)
	except RejectedField as exc:
		raise frappe.ValidationError(str(exc))
	except ValueError as exc:
		raise frappe.ValidationError(str(exc))

	wanted = normalise_doctor_name(clean.get("name1"))
	existing = [
		row
		for row in pmo_repo.doctor_names_at(hospital)
		if normalise_doctor_name(row.get("name1")) == wanted
	]
	if existing and confirm_duplicate not in (1, "1", True, "true", "True"):
		who = ", ".join(
			" ".join(p for p in (r.get("salutation"), r.get("name1")) if p).strip() or r["name"]
			for r in existing[:3]
		)
		raise frappe.ValidationError(
			"A doctor called %s is already listed at this hospital (%s). "
			"Confirm to add another." % (clean.get("name1"), who)
		)

	# Claimed only once the request is going to be written, so a validation
	# failure does not burn the id and block the corrected retry.
	_claim_request("doctor", request_id)

	created = pmo_repo.create_doctor(hospital, clean)
	return {
		"id": created["name"],
		"hospital": hospital,
		"docstatus": created["docstatus"],
		# Echoed so a caller can see it was never populated.
		"user": created["user"],
		"duplicate_of": [r["name"] for r in existing],
	}
