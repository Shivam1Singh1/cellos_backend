"""Hospitals and doctors. Permission-checked reads, one query per call."""

from __future__ import annotations

import frappe

from cellos_backend.repo import ALL_ROWS, guarded_get_list

HOSPITAL_GROUP = "Hospital"

DOCTOR_FIELDS = (
	"name",
	"name1",
	"salutation",
	"qualification",
	"experience_in_years",
	"user",
	"email_id",
	"customer",
)

#: Fields a caller may set when creating a hospital, mapped to the Customer
#: fieldnames that actually exist.
#:
#: The old modal posted `custom_address_line1` and `custom_state`. Neither is a
#: field on Customer - the real ones carry an underscore and a different name -
#: so Frappe dropped both silently on every hospital ever added through that
#: screen. The spellings below are the ones that store.
HOSPITAL_FIELDS = (
	"customer_name",
	"customer_type",
	"territory",
	"custom_hospital_id_uhid",
	"custom_hospital_type",
	"custom_hospital_branch",
	"custom_postal_code",
	"custom_address_line_1",
	"custom_stateprovince",
	"custom_district",
)

FUNDING_FIELD = "custom_funding_categories_for_patients"
FUNDING_LINK_FIELD = "funding_categories_for_patients"


def list_hospitals(names: list[str] | None = None) -> list[dict]:
	"""Customers in the Hospital group, optionally narrowed to `names`.

	`names` of `[]` means "an empty scope" and must return nothing. That is
	different from `None`, which means "no restriction", so the two are kept
	apart rather than both falling through to an unfiltered read.
	"""
	filters: list = [["customer_group", "=", HOSPITAL_GROUP]]
	if names is not None:
		if not names:
			return []
		filters.append(["name", "in", names])

	return guarded_get_list(
		"Customer",
		filters=filters,
		fields=["name", "customer_name"],
		order_by="customer_name asc",
		limit_page_length=ALL_ROWS,
	)


def can_create_hospital() -> bool:
	"""Whether this user may create a Customer at all.

	Read off Frappe rather than guessed from the role: Hospital Admin has read
	only on Customer here, while Sales User, PMO, Store Head and others can
	create. The UI hides the button accordingly, and `create_hospital` is
	permission-checked regardless of what the UI did.
	"""
	return bool(frappe.has_permission("Customer", ptype="create"))


def normalise_hospital_name(value: str | None) -> str:
	"""Fold case and runs of whitespace, so near-identical names compare equal.

	`Apollo  Hospital`, ` apollo hospital ` and `APOLLO HOSPITAL` all reduce to
	the same key. `casefold` rather than `lower` so non-ASCII names fold the way
	their own script expects.
	"""
	if not value:
		return ""
	return " ".join(str(value).split()).casefold()


def existing_hospital_names() -> dict[str, str]:
	"""Normalised name -> the hospital already using it.

	Deliberately **not** permission-scoped, and the one other place `get_all`
	is used. A duplicate is a duplicate whether or not this caller happens to be
	allowed to read the record that already holds the name; scoping the check
	would let a restricted caller create a second hospital with a name that is
	already taken. It reads two name columns and nothing else, and the only
	thing it can reveal is that some hospital already uses the name the caller
	just typed - which is exactly what the error message says.

	Both `name` and `customer_name` are indexed: the site names Customers after
	`customer_name`, but the older hospitals carry codes like `DEL-AID-01` with
	a separate display name, so a new entry could otherwise duplicate the label
	of an existing one without colliding on the id.
	"""
	rows = frappe.get_all(
		"Customer",
		filters={"customer_group": HOSPITAL_GROUP},
		fields=["name", "customer_name"],
		limit_page_length=ALL_ROWS,
	)

	index: dict[str, str] = {}
	for row in rows:
		for value in (row.get("name"), row.get("customer_name")):
			key = normalise_hospital_name(value)
			if key:
				index.setdefault(key, row["name"])
	return index


def create_hospital(values: dict) -> dict:
	"""Insert a Customer in the Hospital group.

	`insert()` is deliberately left permission-checked - no `ignore_permissions`
	- so Frappe refuses a caller who may not create Customers and the endpoint
	decorator turns that into a 403.
	"""
	doc = frappe.new_doc("Customer")
	doc.customer_group = HOSPITAL_GROUP

	for field in HOSPITAL_FIELDS:
		value = values.get(field)
		if value not in (None, ""):
			doc.set(field, value)

	for category in values.get(FUNDING_FIELD) or []:
		if category:
			doc.append(FUNDING_FIELD, {FUNDING_LINK_FIELD: category})

	doc.insert()
	return {"name": doc.name, "customer_name": doc.customer_name}


def funding_categories() -> list[str]:
	"""Options for the funding-categories picker on the add-hospital form.

	Returns an empty list when the caller may not read the doctype, rather than
	letting the refusal escape. This is a reference list for one optional form
	control, not patient data: several roles that may create a Customer have no
	read permission on Funding Categories here, and propagating the error made
	the whole hospital list 403 for them. The form hides the fieldset when the
	list is empty, and create_hospital validates what is submitted regardless.
	"""
	try:
		rows = guarded_get_list(
			"Funding Categories", fields=["name"], order_by="name asc", limit_page_length=ALL_ROWS
		)
	except frappe.PermissionError:
		return []
	return [row["name"] for row in rows]


def list_doctors(hospital: str) -> list[dict]:
	"""Healthcare Professional Profiles attached to one hospital."""
	return guarded_get_list(
		"Healthcare Professional Profile",
		filters={"customer": hospital},
		fields=list(DOCTOR_FIELDS),
		order_by="name1 asc",
		limit_page_length=ALL_ROWS,
	)


def list_doctors_in(hospitals: list[str] | None) -> list[dict]:
	"""Profiles across several hospitals, for the all-hospitals view.

	`None` means unrestricted, `[]` means an empty scope and must return
	nothing - the same distinction `list_hospitals` makes, and for the same
	reason: collapsing them would turn "you may see none" into "you may see
	all".
	"""
	filters: list = [["customer", "is", "set"]]
	if hospitals is not None:
		if not hospitals:
			return []
		filters.append(["customer", "in", hospitals])

	return guarded_get_list(
		"Healthcare Professional Profile",
		filters=filters,
		fields=list(DOCTOR_FIELDS),
		order_by="name1 asc",
		limit_page_length=ALL_ROWS,
	)


def get_doctor(name: str) -> dict | None:
	"""One doctor, or None. Used to check a requested doctor against the scope."""
	rows = guarded_get_list(
		"Healthcare Professional Profile",
		filters={"name": name},
		fields=["name", "name1", "salutation", "customer", "user"],
		limit_page_length=1,
	)
	return rows[0] if rows else None


def get_hospital_name(hospital: str) -> str | None:
	"""Display name for one hospital, or None if it is not readable."""
	rows = guarded_get_list(
		"Customer",
		filters={"name": hospital},
		fields=["name", "customer_name"],
		limit_page_length=1,
	)
	return rows[0].get("customer_name") if rows else None
