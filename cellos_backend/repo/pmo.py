"""Reads for the PMO portfolio grid.

Bulk only. The old page issued one Address lookup per hospital inside a
`forEach`, so rendering 42 hospitals cost 45 requests; everything here is one
query per source regardless of how many hospitals come back.
"""

from __future__ import annotations

import frappe

from cellos_backend.repo import ALL_ROWS, chunked, guarded_get_list
from cellos_backend.repo.directory import HOSPITAL_GROUP

#: Customer fields the grid renders. `custom_region` is deliberately absent:
#: the old page read it for its Zone column, but no such field exists on
#: Customer, so that column was always a dash.
HOSPITAL_FIELDS = (
	"name",
	"customer_name",
	"custom_hospital_type",
	"custom_hospital_branch",
	"custom_hospital_address",
	"custom_hospital_subtype",
	"custom_public_subtype",
	"custom_private_subtype",
	"territory",
	"custom_stateprovince",
	"custom_postal_code",
	"custom_district",
)

ACCREDITATION_FIELD = "laboratory_facility_is_accredited_by"


def hospital_rows() -> list[dict]:
	"""Every hospital Customer, newest first, as the old grid ordered them."""
	return guarded_get_list(
		"Customer",
		filters={"customer_group": HOSPITAL_GROUP},
		fields=list(HOSPITAL_FIELDS),
		order_by="creation desc",
		limit_page_length=ALL_ROWS,
	)


def addresses_for(hospital_ids: list[str]) -> dict[str, dict]:
	"""Hospital id -> its first linked Address.

	Addresses hang off Customer through `Dynamic Link`, so the link row is
	pulled in as a joined field and used to group. One query for the whole
	grid; the old page ran one per hospital.
	"""
	if not hospital_ids:
		return {}

	found: dict[str, dict] = {}
	for chunk in chunked(hospital_ids):
		rows = guarded_get_list(
			"Address",
			filters=[
				["Dynamic Link", "link_doctype", "=", "Customer"],
				["Dynamic Link", "link_name", "in", chunk],
			],
			fields=[
				"`tabDynamic Link`.`link_name` as hospital",
				"city",
				"state",
				"pincode",
				"country",
			],
			limit_page_length=ALL_ROWS,
		)
		for row in rows:
			hospital = row.get("hospital")
			# First row wins, matching the old `limit: 1` per hospital.
			if hospital and hospital not in found:
				found[hospital] = row
	return found


def accredited_hospitals() -> set[str]:
	"""Hospitals with an accreditation recorded on a live Hospital Facility.

	The old page built this list by re-reading **every** hospital Customer and
	then testing `accreditedIds.includes(id)`, which is true for all of them -
	so the Accredited column read yes for every row regardless. This reads the
	field that actually records it, and skips cancelled facilities.
	"""
	rows = guarded_get_list(
		"Hospital Facility",
		filters=[
			["docstatus", "!=", 2],
			[ACCREDITATION_FIELD, "is", "set"],
			["hospital_name", "is", "set"],
		],
		fields=["hospital_name"],
		limit_page_length=ALL_ROWS,
	)
	return {row["hospital_name"] for row in rows if row.get("hospital_name")}


def count_patients_at(hospital_ids: list[str]) -> int:
	"""Patients whose treating hospital is one of these.

	Same definition as the old `Total Patients` card, which counted across
	every hospital rather than the filtered subset.
	"""
	if not hospital_ids:
		return 0

	total = 0
	for chunk in chunked(hospital_ids):
		rows = guarded_get_list(
			"Patient",
			filters=[["custom_hospital_name_patient_treatment__hospital", "in", chunk]],
			fields=["name"],
			limit_page_length=ALL_ROWS,
		)
		total += len(rows)
	return total


#: The Link field on Patient that records the treating hospital. This is the
#: field the old Total Patients card counted on, and the one used here for the
#: per-hospital breakdown so the card and the column agree.
PATIENT_HOSPITAL_FIELD = "custom_hospital_name_patient_treatment__hospital"

#: Fields the doctor lookup searches. `name1` is the display name on
#: Healthcare Professional Profile; `name` is the record id.
DOCTOR_NAME_FIELD = "name1"


def patient_counts_by_hospital(hospital_ids: list[str]) -> dict[str, int]:
	"""Hospital id -> number of patients treated there.

	One query per chunk rather than one per hospital. The old page had no
	per-hospital figure at all, which is why its Total Patients card could not
	follow the filters; this is what lets the rebuilt card do so.
	"""
	if not hospital_ids:
		return {}

	counts: dict[str, int] = {}
	for chunk in chunked(hospital_ids):
		rows = guarded_get_list(
			"Patient",
			filters=[[PATIENT_HOSPITAL_FIELD, "in", chunk]],
			fields=[PATIENT_HOSPITAL_FIELD],
			limit_page_length=ALL_ROWS,
		)
		for row in rows:
			hospital = row.get(PATIENT_HOSPITAL_FIELD)
			if hospital:
				counts[hospital] = counts.get(hospital, 0) + 1
	return counts


def hospitals_for_patient(term: str) -> set[str]:
	"""Hospitals treating any patient whose id matches `term`.

	Reads the Link field rather than the old page's `custom_trial_site_hospital_name`,
	which is free text that was then matched against hospital names with
	`includes` in both directions - so a short hospital name could pull in the
	wrong row. A Link is exact, so this answers the same question correctly.
	"""
	if not term:
		return set()

	rows = guarded_get_list(
		"Patient",
		filters=[["name", "like", "%%%s%%" % term]],
		fields=[PATIENT_HOSPITAL_FIELD],
		limit_page_length=ALL_ROWS,
	)
	return {row[PATIENT_HOSPITAL_FIELD] for row in rows if row.get(PATIENT_HOSPITAL_FIELD)}


def hospitals_for_doctor(term: str) -> set[str]:
	"""Hospitals employing any doctor whose name or id matches `term`.

	One query with an OR, where the old page issued a `name1` search and then a
	second `name` search only if the first came back empty - and declared
	`filters` twice in the same object literal, so its first filter never
	applied at all.
	"""
	if not term:
		return set()

	like = "%%%s%%" % term
	rows = guarded_get_list(
		"Healthcare Professional Profile",
		or_filters=[[DOCTOR_NAME_FIELD, "like", like], ["name", "like", like]],
		fields=["customer"],
		limit_page_length=ALL_ROWS,
	)
	return {row["customer"] for row in rows if row.get("customer")}


#: The six yes/no answers the old View modal turned into tags.
FACILITY_FIELDS = (
	"does_the_hospital_have_a_bmt_unit",
	"does_the_hospital_have_a_functional_icu",
	"prior_experience_in_administering_car_t_cell_therapy",
	"24hour_pharmacy_with_access_to_medications",
	"pharmacy_with_prompt_access_to_medications_adequate",
	"does_the_hospital_have_refrigerator_with_a_temperature_monitor",
)

#: Patient -> treating doctor. Same field the old per-doctor counts used.
PHYSICIAN_FIELD = "custom_treating_physician_name"


def facility_for(hospital: str) -> dict | None:
	"""The newest live Hospital Facility for one hospital, or None.

	`docstatus != 2` so a cancelled facility stops describing the hospital;
	the old page read the newest record whatever its state.
	"""
	rows = guarded_get_list(
		"Hospital Facility",
		filters=[["hospital_name", "=", hospital], ["docstatus", "!=", 2]],
		fields=["name", ACCREDITATION_FIELD, *FACILITY_FIELDS],
		order_by="creation desc",
		limit_page_length=1,
	)
	return rows[0] if rows else None


def gap_analysis_rows(hospital: str) -> list[dict]:
	"""Gap Analysis records for one hospital, newest first.

	May raise PermissionError: on this site Gap Analysis is granted to Sales
	User and System Manager only, so a PMO-only caller cannot read it. The
	service catches that and reports the section as unavailable rather than
	failing the whole panel.
	"""
	return guarded_get_list(
		"Gap Analysis",
		filters={"hospital": hospital},
		fields=["name", "docstatus"],
		order_by="creation desc",
		limit_page_length=ALL_ROWS,
	)


def doctors_at(hospital: str) -> list[dict]:
	"""Doctors attached to one hospital.

	The old page filtered on `customer in [id, name]` because it was unsure
	which it held. `customer` is a Link to Customer, so the id is the only
	thing that can be stored there; matching on the display name as well could
	only ever add a false positive.
	"""
	return guarded_get_list(
		"Healthcare Professional Profile",
		filters=[["customer", "=", hospital]],
		fields=["name", "name1", "salutation", "qualification", "experience_in_years"],
		order_by="name1 asc",
		limit_page_length=ALL_ROWS,
	)


def patient_ids_by_doctor(doctor_ids: list[str]) -> dict[str, list[str]]:
	"""Doctor -> the ids of the patients they treat.

	One bulk read for every doctor on the screen. The old page ran this query
	twice per doctor - once for the leukapheresis count and again, identically,
	for the infusion count - so a hospital with ten doctors cost twenty of
	these before the counts even started.
	"""
	if not doctor_ids:
		return {}

	by_doctor: dict[str, list[str]] = {}
	for chunk in chunked(doctor_ids):
		rows = guarded_get_list(
			"Patient",
			filters=[[PHYSICIAN_FIELD, "in", chunk]],
			fields=["name", PHYSICIAN_FIELD],
			limit_page_length=ALL_ROWS,
		)
		for row in rows:
			doctor = row.get(PHYSICIAN_FIELD)
			if doctor:
				by_doctor.setdefault(doctor, []).append(row["name"])
	return by_doctor


def inbound_counts(patient_ids: list[str]) -> dict[str, int]:
	"""Patient id -> number of In - Bound records."""
	if not patient_ids:
		return {}

	counts: dict[str, int] = {}
	for chunk in chunked(patient_ids):
		rows = guarded_get_list(
			"In - Bound",
			filters=[["patient", "in", chunk]],
			fields=["patient"],
			limit_page_length=ALL_ROWS,
		)
		for row in rows:
			if row.get("patient"):
				counts[row["patient"]] = counts.get(row["patient"], 0) + 1
	return counts


def infusion_counts(patient_ids: list[str]) -> dict[str, int]:
	"""Patient id -> number of submitted CarT Manufacturing records.

	May raise PermissionError: CarT Manufacturing is not granted to PMO on
	this site. The service degrades that column rather than failing the table.
	"""
	if not patient_ids:
		return {}

	counts: dict[str, int] = {}
	for chunk in chunked(patient_ids):
		rows = guarded_get_list(
			"CarT Manufacturing",
			filters=[["patient", "in", chunk], ["docstatus", "=", 1]],
			fields=["patient"],
			limit_page_length=ALL_ROWS,
		)
		for row in rows:
			if row.get("patient"):
				counts[row["patient"]] = counts.get(row["patient"], 0) + 1
	return counts


def hospital_display_name(hospital: str) -> str | None:
	"""`customer_name` for one hospital, permission-checked."""
	rows = guarded_get_list(
		"Customer",
		filters=[["name", "=", hospital], ["customer_group", "=", HOSPITAL_GROUP]],
		fields=["name", "customer_name"],
		limit_page_length=1,
	)
	if not rows:
		return None
	return rows[0].get("customer_name") or rows[0]["name"]


# --- writes -----------------------------------------------------------------
#
# Every write below goes through the Frappe document API (`frappe.get_doc`,
# `.save()`, `.insert()`), never `frappe.db.set_value` and never SQL. That is
# what keeps DocType validation, the India Compliance hooks, the two Customer
# Server Scripts and the permission check in play. `ignore_permissions` is not
# passed anywhere.


def customer_for_edit(hospital: str) -> dict | None:
	"""The basic-info fields plus `modified`, permission-checked."""
	rows = guarded_get_list(
		"Customer",
		filters=[["name", "=", hospital], ["customer_group", "=", HOSPITAL_GROUP]],
		fields=[
			"name",
			"modified",
			"customer_name",
			"custom_hospital_id_uhid",
			"custom_hospital_type",
			"custom_hospital_subtype",
			"custom_public_subtype",
			"custom_private_subtype",
			"territory",
			"custom_hospital_branch",
			"custom_address_line_1",
			"custom_stateprovince",
			"custom_postal_code",
			"custom_district",
			# Read-only here. The Server Script owns it; the form only previews
			# what that script is about to make of it.
			"custom_hospital_address",
		],
		limit_page_length=1,
	)
	return rows[0] if rows else None


ADDRESS_READ_FIELDS = (
	"name",
	"modified",
	"address_title",
	"address_type",
	"address_line1",
	"address_line2",
	"city",
	"county",
	"state",
	"country",
	"pincode",
	"email_id",
	"phone",
	"fax",
	"is_primary_address",
	"is_shipping_address",
)


def addresses_for_hospital(hospital: str) -> list[dict]:
	"""Every Address linked to one hospital, newest first, with `modified`."""
	return guarded_get_list(
		"Address",
		filters=[
			["Dynamic Link", "link_doctype", "=", "Customer"],
			["Dynamic Link", "link_name", "=", hospital],
		],
		fields=list(ADDRESS_READ_FIELDS),
		# Qualified: the Dynamic Link join puts a second `creation` in scope,
		# and an unqualified one is ambiguous to MariaDB.
		order_by="`tabAddress`.`creation` desc",
		limit_page_length=ALL_ROWS,
	)


def address_links(address: str) -> list[dict]:
	"""Every record this address is attached to.

	Read with `get_all` rather than `get_list` on purpose: this answers "is
	this address shared", and a link the caller cannot read is still a link.
	Hiding it would let a shared address be edited as though it were private.
	Only the doctype and name are returned, never the linked record itself.
	"""
	return frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Address", "parent": address},
		fields=["link_doctype", "link_name"],
		order_by="idx asc",
	)


def update_customer(hospital: str, values: dict) -> str:
	"""Apply the basic-info changes. Permissions and hooks both run."""
	doc = frappe.get_doc("Customer", hospital)
	for field, value in values.items():
		doc.set(field, value)
	doc.save()
	return doc.modified


def create_address(hospital: str, title: str, values: dict) -> dict:
	"""Insert an Address already linked to this hospital.

	The link is built here, from the hospital the caller was verified against,
	so no request can choose what the address attaches to.
	"""
	doc = frappe.get_doc(
		{
			"doctype": "Address",
			"address_title": title,
			**values,
			"links": [{"link_doctype": "Customer", "link_name": hospital}],
		}
	)
	doc.insert()
	return {"name": doc.name, "modified": doc.modified}


def update_address(address: str, values: dict) -> str:
	"""Apply address changes. `links` is never touched."""
	doc = frappe.get_doc("Address", address)
	for field, value in values.items():
		doc.set(field, value)
	doc.save()
	return doc.modified


def doctor_names_at(hospital: str) -> list[dict]:
	"""Existing doctors at one hospital, for the duplicate check.

	Name and salutation only. Enough to tell the person which record they may
	be about to duplicate, without pulling a profile they did not ask for.
	"""
	return guarded_get_list(
		"Healthcare Professional Profile",
		filters=[["customer", "=", hospital]],
		fields=["name", "name1", "salutation", "qualification"],
		limit_page_length=ALL_ROWS,
	)


def create_doctor(hospital: str, values: dict) -> dict:
	"""Insert a Healthcare Professional Profile as a DRAFT.

	`.insert()` leaves docstatus 0, which is what the old page produced through
	`frappe.client.insert` - 44 of the 46 profiles on this site are drafts. The
	`guard_profile` hook is wired to `validate`, so it runs here; nothing in
	this module bypasses it.

	`customer` is set from the argument, never from `values`, and `user` is
	never set at all.
	"""
	doc = frappe.get_doc(
		{
			"doctype": "Healthcare Professional Profile",
			"customer": hospital,
			**values,
		}
	)
	doc.insert()
	return {"name": doc.name, "docstatus": doc.docstatus, "user": doc.get("user") or ""}
