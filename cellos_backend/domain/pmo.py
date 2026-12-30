"""PMO dashboard policy and shaping rules.

Pure Python: no frappe, no database, no request - like the rest of this
package, so the rules can be exercised without a site.

Kept separate from `domain.access` on purpose. That module answers "how much of
the *patient* data may you see" and is shared with the hospital dashboard;
this one answers "may you open the PMO portfolio at all", which is a different
question with a different answer. Keeping them apart means tightening one
cannot quietly move the other.
"""

from __future__ import annotations

from collections.abc import Iterable

#: Roles that may open the PMO dashboard. Nobody else, by instruction.
#:
#: `Projects Manager` was in the previous set because the old `roleRoutes` in
#: cellos.js mapped it to /pmo-dashboard. It has been removed: 25 accounts hold
#: it without holding PMO, and those accounts now get 403. That is a deliberate
#: narrowing, not an oversight.
#:
#: Administrator is not named separately. On this site that account carries the
#: System Manager role, so it is admitted by the set above; if that ever stops
#: being true the Administrator loses access and the fix belongs here.
PMO_DASHBOARD_ROLES = frozenset({"PMO", "System Manager"})

#: What the old page printed for anything it had no value for.
DASH = "—"


def may_open_pmo(roles: Iterable[str] | None) -> bool:
	"""Whether these roles reach the PMO dashboard.

	Fail closed: an empty or unrecognised role set is refused rather than
	admitted with an empty portfolio, so "you may not" is never mistaken for
	"there is nothing here".
	"""
	return bool(set(roles or ()) & PMO_DASHBOARD_ROLES)


def or_dash(value: object) -> str:
	"""A trimmed string, or the em dash the old grid used for a blank cell."""
	text = "" if value is None else str(value).strip()
	return text or DASH


def join_branch(branch: object, premises: object) -> str:
	"""The old Branch cell: two Customer fields joined with " - ".

	Both halves fall back to a dash independently, which is what the old page
	did, so a hospital with a branch but no premises reads "Mumbai - —" rather
	than losing the half that is known.
	"""
	return "%s - %s" % (or_dash(branch), or_dash(premises))


def resolve_subtype(subtype: object, public: object, private: object) -> str:
	"""Hospital subtype, with the public/private detail appended.

	The old page rendered `Public — Government Hospital` as a badge built in
	the template. The composition happens here so the API is what decides, and
	the screen only paints it.
	"""
	head = or_dash(subtype)
	if head == DASH:
		return DASH

	detail = ""
	if head == "Public":
		detail = or_dash(public)
	elif head == "Private":
		detail = or_dash(private)

	return head if detail in ("", DASH) else "%s — %s" % (head, detail)


# --- editable fields --------------------------------------------------------
#
# Allow-lists, not deny-lists. A field absent from these tuples cannot be
# written through the PMO screens however it is spelled in the request, so a
# new field added to the DocType is closed by default rather than open.

#: Customer fields the hospital basic-info form may write.
#:
#: Deliberately absent, each for a reason:
#:   name                        the record id; regenerating it would re-key
#:                               every link pointing at this hospital
#:   custom_hospital_id_uhid     excluded pending a decision - the old form
#:                               allowed it, the brief says the hospital ID is
#:                               not editable here
#:   customer_group              must stay "Hospital" or the row leaves the
#:                               portfolio entirely
#:   custom_hospital_address     DERIVED. The "Hospital Address" Server Script
#:                               rebuilds it on every Customer save from the
#:                               five fields below, so writing it here would be
#:                               overwritten in the same transaction
#:   custom_type                 feeds the R- prefix in the id generator
#:   custom_funding_categories_for_patients   child table, out of scope
#:   accreditation               not on Customer at all; it lives on Hospital
#:                               Facility and is not editable from this screen
HOSPITAL_FIELDS: tuple[str, ...] = (
	"customer_name",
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
)

#: Address fields the address form may write.
#:
#: `links` is absent on purpose: the Dynamic Link child table is what decides
#: which records an address belongs to, and letting a form rewrite it would let
#: one hospital's screen attach an address to another record. The link is set
#: once, by the server, when the address is created.
#:
#: `address_title` is absent for the same reason it is set once - it is derived
#: from the hospital name at creation.
ADDRESS_FIELDS: tuple[str, ...] = (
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

#: Required on the address form, matching what the old modal enforced.
ADDRESS_REQUIRED: tuple[str, ...] = (
	"address_type",
	"address_line1",
	"city",
	"country",
	"email_id",
)

#: Checkbox fields, coerced to 0/1 so a string "false" cannot become truthy.
ADDRESS_FLAGS: tuple[str, ...] = ("is_primary_address", "is_shipping_address")

#: Values the two hospital-type selects accept. Checked here as well as by
#: Frappe, so a bad value is a readable message rather than a DocType error.
HOSPITAL_TYPES: tuple[str, ...] = ("Domestic", "International")
HOSPITAL_SUBTYPES: tuple[str, ...] = ("Public", "Private")
PUBLIC_SUBTYPES: tuple[str, ...] = ("Government Hospital", "Centralized", "Individual")
PRIVATE_SUBTYPES: tuple[str, ...] = (
	"Charitable Trust",
	"Cooperative",
	"Private",
	"Single Clinic",
)

#: Address Type options, from the DocType's own Select.
ADDRESS_TYPES: tuple[str, ...] = (
	"Billing",
	"Shipping",
	"Office",
	"Personal",
	"Plant",
	"Postal",
	"Shop",
	"Subsidiary",
	"Warehouse",
	"Current",
	"Permanent",
	"Other",
)


class RejectedField(ValueError):
	"""A field arrived that the form is not allowed to write."""


def take_allowed(values: dict, allowed: tuple[str, ...]) -> dict:
	"""Only the allowed fields, with strings trimmed.

	Raises rather than dropping silently. A request carrying a field the form
	cannot write is a bug or an attempt; either way the caller should hear
	about it instead of watching the value vanish.
	"""
	if not isinstance(values, dict):
		raise RejectedField("Expected an object of field values.")

	unknown = sorted(set(values) - set(allowed))
	if unknown:
		raise RejectedField(
			"These fields cannot be edited here: %s" % ", ".join(unknown)
		)

	return {k: (v.strip() if isinstance(v, str) else v) for k, v in values.items()}


def check_choice(field: str, value: object, options: tuple[str, ...]) -> None:
	"""A Select field must hold one of its options, or nothing."""
	if value in (None, ""):
		return
	if value not in options:
		raise ValueError("%s must be one of: %s" % (field, ", ".join(options)))


def validate_hospital(values: dict) -> dict:
	"""Server-side rules for the basic-info form."""
	check_choice("Hospital type", values.get("custom_hospital_type"), HOSPITAL_TYPES)
	check_choice("Hospital subtype", values.get("custom_hospital_subtype"), HOSPITAL_SUBTYPES)
	check_choice("Public subtype", values.get("custom_public_subtype"), PUBLIC_SUBTYPES)
	check_choice("Private subtype", values.get("custom_private_subtype"), PRIVATE_SUBTYPES)

	if "customer_name" in values and not values["customer_name"]:
		raise ValueError("Hospital name cannot be emptied.")

	# Collapse internal whitespace so what is stored is what was typed.
	if values.get("customer_name"):
		values["customer_name"] = " ".join(str(values["customer_name"]).split())

	# The subtype detail only means something under its own parent.
	subtype = values.get("custom_hospital_subtype")
	if subtype == "Public":
		values["custom_private_subtype"] = ""
	elif subtype == "Private":
		values["custom_public_subtype"] = ""
	elif subtype in ("", None) and "custom_hospital_subtype" in values:
		values["custom_public_subtype"] = ""
		values["custom_private_subtype"] = ""

	return values


def validate_address(values: dict, creating: bool) -> dict:
	"""Server-side rules for the address form.

	India Compliance adds its own validation on save (GSTIN, state codes), and
	ERPNext requires a state for India. Those run afterwards and their messages
	are passed through; these checks are the ones worth catching early with
	wording a person can act on.
	"""
	check_choice("Address type", values.get("address_type"), ADDRESS_TYPES)

	if creating:
		missing = [f for f in ADDRESS_REQUIRED if not values.get(f)]
	else:
		# On edit only the fields actually sent are checked, so a partial save
		# cannot be rejected for a field it never touched.
		missing = [f for f in ADDRESS_REQUIRED if f in values and not values[f]]
	if missing:
		raise ValueError(
			"These are required: %s" % ", ".join(f.replace("_", " ") for f in missing)
		)

	email = values.get("email_id")
	if email and ("@" not in email or email.startswith("@") or email.endswith("@")):
		raise ValueError("Enter a valid email address.")

	pincode = values.get("pincode")
	if pincode and not str(pincode).replace(" ", "").isalnum():
		raise ValueError("Postal code may only contain letters, digits and spaces.")

	for flag in ADDRESS_FLAGS:
		if flag in values:
			values[flag] = 1 if values[flag] in (1, "1", True, "true", "True") else 0

	return values


#: The five Customer fields the "Hospital Address" Server Script joins.
DERIVED_ADDRESS_SOURCES: tuple[str, ...] = (
	"custom_address_line_1",
	"custom_district",
	"custom_hospital_branch",
	"custom_stateprovince",
	"custom_postal_code",
)


def rebuild_hospital_address(values: dict) -> str:
	"""What the Server Script will write to `custom_hospital_address`.

	Mirrored here, not called, because that script runs inside Frappe on save
	and there is no way to ask it in advance. Keeping a copy means the form can
	show what the save is about to do; the script remains the only thing that
	actually writes the field, and is not modified.

	Audited on this site: of 42 hospitals, 30 already match this output and 12
	are blank and would gain text. None would lose text. The preview exists so
	that stays true as the data changes.
	"""
	parts = []
	if values.get("custom_address_line_1"):
		parts.append(str(values["custom_address_line_1"]))
	if values.get("custom_district"):
		parts.append(str(values["custom_district"]))
	if values.get("custom_hospital_branch"):
		parts.append(str(values["custom_hospital_branch"]))

	state = values.get("custom_stateprovince")
	postal = values.get("custom_postal_code")
	if state and postal:
		parts.append("%s - %s" % (state, postal))
	elif state:
		parts.append(str(state))
	elif postal:
		parts.append(str(postal))

	return "\n".join(parts)


# --- doctors ----------------------------------------------------------------

#: Healthcare Professional Profile fields the Add Doctor form may write.
#:
#: `customer` is absent on purpose: the hospital is set by the server from the
#: record the form was opened on, so no request can attach a doctor elsewhere.
#:
#: `user` is absent and must stay absent. Linking a Profile to a User is what
#: grants that person hospital-scoped data access through
#: `repo.scope.hospitals_from_profiles`, so accepting it here would turn
#: "add a doctor" into "grant someone access". It is rejected as an unknown
#: field like any other, and tested for.
DOCTOR_FIELDS: tuple[str, ...] = (
	"salutation",
	"name1",
	"qualification",
	"experience_in_years",
	"medical_license_number",
	"contact_no",
	"email_id",
)

#: Required by the DocType (`reqd=1`) minus `customer`, which the server sets.
DOCTOR_REQUIRED: tuple[str, ...] = ("salutation", "name1", "qualification")

#: The Salutation select, as the DocType defines it.
SALUTATIONS: tuple[str, ...] = ("Prof.", "Dr.", "MD/DO", "Mr.", "Mrs.", "Ms.")

#: Stripped before comparing two doctor names, so "Dr. Rao", "dr rao" and
#: "Rao" are recognised as the same person at the same hospital.
_NAME_PREFIXES = ("dr.", "dr", "prof.", "prof", "md/do", "mr.", "mr", "mrs.", "mrs", "ms.", "ms")


def normalise_doctor_name(value: object) -> str:
	"""A doctor name reduced to what makes two entries the same person.

	Lower-cased, internal whitespace collapsed, and a leading salutation
	removed - the old page stored the salutation in its own field but people
	type it into the name as well, so "Dr. Rao" and "Rao" are one doctor.
	"""
	text = " ".join(str(value or "").split()).lower()
	for prefix in _NAME_PREFIXES:
		if text.startswith(prefix + " "):
			text = text[len(prefix) + 1 :].strip()
			break
	return text


def validate_doctor(values: dict) -> dict:
	"""Server-side rules for the Add Doctor form.

	Checked here as well as in the browser: the browser copy is a convenience,
	this one is the rule. The old page validated only in JavaScript, so a
	direct call could create a profile with no name at all.
	"""
	check_choice("Salutation", values.get("salutation"), SALUTATIONS)

	missing = [f for f in DOCTOR_REQUIRED if not values.get(f)]
	if missing:
		raise ValueError(
			"These are required: %s"
			% ", ".join(f.replace("name1", "name").replace("_", " ") for f in missing)
		)

	if values.get("name1"):
		values["name1"] = " ".join(str(values["name1"]).split())

	email = values.get("email_id")
	if email and ("@" not in email or email.startswith("@") or email.endswith("@")):
		raise ValueError("Enter a valid email address.")

	years = values.get("experience_in_years")
	if years not in (None, ""):
		try:
			years_int = int(years)
		except (TypeError, ValueError):
			raise ValueError("Experience must be a whole number of years.")
		if years_int < 0 or years_int > 80:
			raise ValueError("Experience must be between 0 and 80 years.")
		values["experience_in_years"] = years_int

	return values
