"""Dummy data for `test_site`: two hospitals that must never see each other.

Run it with::

    bench --site test_site execute \
        cellos_backend.tests.fixtures.setup_test_site.run

What it builds, and why each piece is here rather than being simplified away:

* **Two hospitals**, `TST-AAA-01` and `TST-BBB-01`. Two, because every claim
  this module exists to support is a claim that one of them cannot reach the
  other. One hospital can prove nothing.
* **A Hospital Admin and a Doctor in each.** They reach their scope by two
  different routes, and the routes are not interchangeable - an admin is named
  as a facility's administration point of contact, a doctor is linked through
  a Healthcare Professional Profile. Seeding only one route would leave the
  other untested.
* **A submitted Hospital Facility and a submitted profile.** `repo.scope`
  counts only `docstatus = 1`; a draft grants nothing, deliberately. Seeding
  drafts would produce two accounts with no scope and tests that pass for the
  wrong reason.
* **Three patients each**, every one linked to both its hospital and its
  doctor, so a cross-hospital read has something real to fail to reach.

Nothing here is clinical. Names are invented, emails are on `.invalid`
(RFC 2606), which can never be routed, so no seeding run can mail a real
person.

Idempotent: re-running updates in place and re-submits nothing that is already
submitted. It never deletes, so it cannot be used to clear a site.
"""

from __future__ import annotations

import frappe

# --- the guard ------------------------------------------------------------
#
# This script writes patients, users and roles. Pointed at the wrong site it
# would write them into real data, and a `--site` flag is one keystroke from
# the wrong value. The allow-list is the whole safety mechanism; it is checked
# before the first write and there is no flag to skip it.

ALLOWED_SITES = frozenset({"test_site"})


class WrongSite(Exception):
	"""Raised rather than writing dummy data into a site that is not test_site."""


def _assert_test_site() -> str:
	site = getattr(frappe.local, "site", None)
	if site not in ALLOWED_SITES:
		raise WrongSite(
			"setup_test_site refuses to run on %r. Allowed: %s. "
			"This script creates users, hospitals and patients; it is for a "
			"throwaway site only." % (site, ", ".join(sorted(ALLOWED_SITES)))
		)
	return site


# --- what gets built ------------------------------------------------------

#: The Detail row title `repo.scope.hospitals_from_facility_contacts` keys on.
#: Must stay byte-identical to `repo.scope.ADMIN_CONTACT_TITLE` or an admin
#: resolves to no hospitals. Imported rather than retyped for that reason.
from cellos_backend.repo.scope import ADMIN_CONTACT_TITLE  # noqa: E402

HOSPITALS = (
	{
		"id": "TST-AAA-01",
		"name": "Test Hospital Alpha",
		"city": "Alphaville",
		"admin": {"email": "admin.alpha@test.invalid", "first": "Asha", "last": "Alpha"},
		"doctor": {
			"email": "doctor.alpha@test.invalid",
			"first": "Anil",
			"last": "Alvares",
			"qualification": "MD, DM (Haematology)",
		},
		"patients": (
			{"first": "Padma", "last": "Alpha", "sex": "Female"},
			{"first": "Pranav", "last": "Alpha", "sex": "Male"},
			{"first": "Priya", "last": "Alpha", "sex": "Female"},
		),
	},
	{
		"id": "TST-BBB-01",
		"name": "Test Hospital Beta",
		"city": "Betatown",
		"admin": {"email": "admin.beta@test.invalid", "first": "Bela", "last": "Beta"},
		"doctor": {
			"email": "doctor.beta@test.invalid",
			"first": "Bimal", "last": "Bose",
			"qualification": "MBBS, MD (Oncology)",
		},
		"patients": (
			{"first": "Qamar", "last": "Beta", "sex": "Male"},
			{"first": "Qudsia", "last": "Beta", "sex": "Female"},
			{"first": "Quentin", "last": "Beta", "sex": "Male"},
		),
	},
)

#: Patient's link to its hospital and its clinician. Same two custom fields
#: `repo.patients` and `repo.journey` read, so a patient seeded here is
#: reachable by exactly the query the services use.
PATIENT_HOSPITAL_FIELD = "custom_hospital_name_patient_treatment__hospital"
PATIENT_DOCTOR_FIELD = "custom_treating_physician_name"


# --- helpers --------------------------------------------------------------


def _say(message: str) -> None:
	print("  %s" % message)


def _ensure_master(doctype: str, fieldname: str, value: str) -> str:
	"""A single-field master row, named after the value it carries."""
	if frappe.db.exists(doctype, value):
		return value
	doc = frappe.get_doc({"doctype": doctype, fieldname: value})
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_user(spec: dict, roles: tuple[str, ...]) -> str:
	"""A disabled-welcome-mail user holding exactly `roles`.

	Roles are added, never removed: the point is to grant the role the tests
	need without quietly taking away anything a previous run or a person set up
	by hand.
	"""
	email = spec["email"]

	if frappe.db.exists("User", email):
		user = frappe.get_doc("User", email)
	else:
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": spec["first"],
				"last_name": spec["last"],
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		)
		user.flags.no_welcome_mail = True
		user.insert(ignore_permissions=True)

	held = {row.role for row in user.get("roles", [])}
	missing = [role for role in roles if role not in held]
	if missing:
		for role in missing:
			user.append("roles", {"role": role})
		user.flags.ignore_permissions = True
		user.save(ignore_permissions=True)
		_say("user %s +roles %s" % (email, ", ".join(missing)))
	else:
		_say("user %s (roles already held)" % email)

	return email


def _ensure_hospital(spec: dict) -> str:
	"""The hospital itself: a Customer in the `Hospital` customer group."""
	hospital_id = spec["id"]

	if frappe.db.exists("Customer", hospital_id):
		_say("hospital %s exists" % hospital_id)
		return hospital_id

	# `customer_name` is what every screen displays; the id is the record name,
	# which is why it is set explicitly rather than left to the naming series.
	doc = frappe.get_doc(
		{
			"doctype": "Customer",
			"name": hospital_id,
			"customer_name": spec["name"],
			"customer_group": "Hospital",
			"customer_type": "Company",
			# The city column the hospital list and the PMO grid both read.
			"custom_district": spec["city"],
		}
	)
	doc.flags.name_set = True
	doc.insert(ignore_permissions=True)
	_say("hospital %s created" % hospital_id)
	return hospital_id


def _ensure_profile(hospital: str, spec: dict, user: str) -> str:
	"""A SUBMITTED Healthcare Professional Profile linking user -> hospital.

	Submitted on purpose: `repo.scope.hospitals_from_profiles` filters on
	`docstatus = 1`, so a draft profile would leave this doctor with no scope
	and the isolation tests would pass without ever exercising a real grant.

	The name is left entirely to Frappe. The identifier rule for this doctype
	lives on the server and the brief is to reuse it, not to reproduce it, so
	nothing here sets or predicts `name`.
	"""
	existing = frappe.db.get_value(
		"Healthcare Professional Profile",
		{"user": user, "customer": hospital, "docstatus": 1},
		"name",
	)
	if existing:
		_say("profile %s exists (submitted)" % existing)
		return existing

	doc = frappe.get_doc(
		{
			"doctype": "Healthcare Professional Profile",
			"salutation": "Dr.",
			"name1": "%s %s" % (spec["first"], spec["last"]),
			"qualification": spec["qualification"],
			"customer": hospital,
			"hospital_name": hospital,
			"user": user,
			"email_id": spec["email"],
			"contact_no": "0000000000",
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()
	_say("profile %s created and submitted" % doc.name)
	return doc.name


def _ensure_facility(hospital: str, admin_spec: dict) -> str:
	"""A SUBMITTED Hospital Facility naming the admin as its contact.

	Every `reqd` field on the doctype is filled with a plausible dummy value.
	They are not decoration: Frappe refuses the submit without them, and a
	draft facility grants no scope, so a half-filled record here would silently
	leave the Hospital Admin unable to see their own hospital.
	"""
	existing = frappe.db.get_value(
		"Hospital Facility", {"hospital_name": hospital, "docstatus": 1}, "name"
	)
	if existing:
		_say("facility %s exists (submitted)" % existing)
		return existing

	facility_option = _ensure_master(
		"facilities available in the hospital", "facilities_available_in_the_hospital", "Day Care"
	)
	lab_option = _ensure_master(
		"inhouse laboratory facility", "inhouse_laboratory_facility", "Complete Blood Count"
	)

	doc = frappe.get_doc(
		{
			"doctype": "Hospital Facility",
			"hospital_name": hospital,
			# --- facility section
			"does_the_hospital_have_a_functional_icu": "Yes",
			"location_of_icu_in_the_hospital": "Block A, Level 3",
			"location_of_the_inpatient_facility_in_the_hospital": "Block A, Level 4",
			"location_of_the_outpatient_facility_in_the_hospital": "Block B, Level 1",
			"does_the_hospital_have_a_bmt_unit": "Yes",
			"number_of_bmt_beds_in_the_hospital": 4,
			"a_dedicated_unit_or_ward": "Yes",
			"availability_of_inpatient_and_isolation_wards": "Yes",
			# --- pharmacy and storage
			"24hour_pharmacy_with_access_to_medications": "Yes",
			"pharmacy_with_prompt_access_to_medications_adequate": "Yes",
			"does_the_hospital_have_refrigerator_with_a_temperature_monitor": "Yes",
			# Second, near-identically named field on the same doctype (note the
			# double underscore). Both are `reqd`; filling only one fails.
			"does_the_hospital_have__refrigerator_with_a_temperature_monitor": "Yes",
			"please_specify_the_capacity_of_the_refrigerator": "200 L",
			"capacity_of_the_refrigerator": "200 L",
			"does_the_hospital_have_a_water_bath": "Yes",
			# --- laboratory
			"laboratory_facility_available": "Inhouse",
			"laboratory_facility_is_accredited_by": "NABL",
			"choose_the_facilities_available_in_the_hospital": [
				{"facilities_available_in_the_hospital": facility_option}
			],
			"choose_the_available_tests_in_the_inhouse_laboratory_facility": [
				{"inhouse_laboratory_facility": lab_option}
			],
			# --- cell collection tab. The short fieldnames are the doctype's
			# own; they are not placeholders for something better.
			"mention_the_location_of_the_cell_collection_facility": "Block C, Level 2",
			"mention": "Apheresis Suite 1",
			"is": "Yes",
			"id": "Yes",
			"does": "Yes",
			"if_yes_please_mention_the_sop_number": "SOP-TEST-001",
			# --- the row that actually grants the Hospital Admin their scope
			"detail": [
				{
					"title": ADMIN_CONTACT_TITLE,
					"salutation": "Mr.",
					"first_name": admin_spec["first"],
					"last_name": admin_spec["last"],
					"designation": "Administrator",
					"email": admin_spec["email"],
					"phone": "0000000000",
				}
			],
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()
	_say("facility %s created and submitted" % doc.name)
	return doc.name


def _ensure_patient(hospital: str, doctor: str, spec: dict) -> str:
	"""One patient, linked to both its hospital and its clinician."""
	existing = frappe.db.get_value(
		"Patient",
		{
			"first_name": spec["first"],
			PATIENT_HOSPITAL_FIELD: hospital,
		},
		"name",
	)
	if existing:
		_say("patient %s exists" % existing)
		return existing

	doc = frappe.get_doc(
		{
			"doctype": "Patient",
			"first_name": spec["first"],
			"last_name": spec["last"],
			"sex": spec["sex"],
			"status": "Active",
			PATIENT_HOSPITAL_FIELD: hospital,
			PATIENT_DOCTOR_FIELD: doctor,
		}
	)
	doc.insert(ignore_permissions=True)
	_say("patient %s created" % doc.name)
	return doc.name


# --- entry point ----------------------------------------------------------


def run() -> dict:
	"""Build both hospitals. Returns what was built, for a test to assert on."""
	site = _assert_test_site()
	print("setup_test_site on %s" % site)

	# Seeding is an administrative act; the records it writes are then read
	# back through the permitted path by the tests themselves.
	frappe.set_user("Administrator")

	built: dict = {"site": site, "hospitals": {}}

	for spec in HOSPITALS:
		print("\n%s - %s" % (spec["id"], spec["name"]))

		hospital = _ensure_hospital(spec)
		admin = _ensure_user(spec["admin"], ("Hospital Admin",))
		doctor_user = _ensure_user(spec["doctor"], ("Doctor",))

		profile = _ensure_profile(hospital, spec["doctor"], doctor_user)
		facility = _ensure_facility(hospital, spec["admin"])

		patients = [
			_ensure_patient(hospital, profile, patient) for patient in spec["patients"]
		]

		built["hospitals"][hospital] = {
			"admin": admin,
			"doctor_user": doctor_user,
			"profile": profile,
			"facility": facility,
			"patients": patients,
		}

	frappe.db.commit()

	print("\nDone. Two hospitals, each with one admin, one doctor and %d patients."
		  % len(HOSPITALS[0]["patients"]))
	print("Neither hospital's users may reach the other's patients; that is what")
	print("the isolation tests assert.")
	return built
