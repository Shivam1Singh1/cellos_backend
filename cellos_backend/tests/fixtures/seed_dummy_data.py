"""Two TST- hospitals on site_local that must never see each other.

    bench --site site_local execute \
        cellos_backend.tests.fixtures.seed_dummy_data.run

`site_local` is a real site with 75 customers, 46 clinicians and 37 patients on
it. Every rule below exists because of that.

**Additive only.** Nothing existing is read for modification, let alone edited,
submitted, cancelled or renamed. The only `submit()` calls are on documents
this run created seconds earlier, which is what the scope lookup requires:
`repo.scope` counts `docstatus = 1` only, so a draft grants nothing and a
seeded draft would leave both accounts with no scope and the isolation tests
passing for the wrong reason. The two pre-existing draft facilities
(`09m6os6g3q`, `fat1jf8ell`) are **not** touched.

**Stops rather than reuses.** If any record it means to create already exists,
it aborts before the first write. It never adopts a record it did not make,
because cleanup would then delete somebody else's row.

**Names come from the server, not from here.** Naming on this site is done by
Server Scripts in the database, not by app code:

===========================  ==========================================  =========================
doctype                      rule                                        produces
===========================  ==========================================  =========================
Customer                     Server Script `Hospital_Custom_ID`           ``TST-ALH-01``
                             (Before Save, lines 10-11, 73-76)
Healthcare Prof. Profile     Server Script `Doctor_Custom_ID`             ``TST-ALH-01-ANA-001``
                             (Before Save, lines 12, 30, 48)
Patient                      Server Script `Patient temp ID`              ``TST-ALH-01-01``
                             (Before Save, lines 7, 28-30)
Patient Enrolment Form       ``format:{microcrispr_patient_id}``          mirrors the patient id
Hospital Facility            **none - Frappe hash**                       ``c25vq4tisq``
===========================  ==========================================  =========================

So the `TST-` prefix is obtained by *driving* those rules, never by overriding
them: `Hospital_Custom_ID` takes its first segment from
``custom_hospital_branch[:3].upper()``, so a branch of ``TST`` yields a
``TST-`` hospital, and the clinician, patient and enrolment ids inherit the
hospital id as their own prefix. Setting `doc.name` by hand would bypass the
rule the brief says to reuse, and `Hospital_Custom_ID` would overwrite it
anyway (it recomputes the name for any record where
``frappe.db.exists("Customer", doc.name)`` is false).

**Hospital Facility is the one exception** and cannot carry the prefix: the
doctype has no naming rule at all, so there is nothing to drive. Its generated
name is recorded in the manifest, which is what cleanup actually reads.

**The manifest is the contract.** Every created record is appended to
``sites/site_local/private/cellos_seed_manifest.json`` with its doctype, name
and docstatus. `cleanup_dummy_data.py` deletes what is on that list and
nothing else. The file lives under the bench's `sites/` tree, which no git
repository covers.
"""

from __future__ import annotations

import json
import os

import frappe

from cellos_backend.repo.scope import ADMIN_CONTACT_TITLE

# --- the guard ------------------------------------------------------------
#
# Approved for site_local on 2026-12-30. Every other site is still refused:
# this writes users, hospitals and patients, and `--site` is one keystroke from
# the wrong value. Checked before the first write; there is no skip flag.

ALLOWED_SITES = frozenset({"site_local"})

PREFIX = "TST-"

#: Branch value that makes `Hospital_Custom_ID` emit a TST- first segment.
#: It slices [:3] and upper-cases, so this must be exactly three characters.
BRANCH_CODE = "TST"


class WrongSite(Exception):
	"""Raised rather than writing dummy data into a site that is not allowed."""


class AlreadyExists(Exception):
	"""A record this run intends to create is already present.

	Deliberately fatal. Reusing it would mean the manifest claims ownership of
	a record this run did not make, and cleanup would later delete it.
	"""


def _assert_allowed_site() -> str:
	site = getattr(frappe.local, "site", None)
	if site not in ALLOWED_SITES:
		raise WrongSite(
			"seed_dummy_data refuses to run on %r. Allowed: %s. It creates "
			"users, hospitals and patients." % (site, ", ".join(sorted(ALLOWED_SITES)))
		)
	return site


def manifest_path() -> str:
	"""Where the list of created records lives. Outside every git repo."""
	return os.path.join(frappe.get_site_path("private"), "cellos_seed_manifest.json")


# --- what gets built ------------------------------------------------------
#
# `customer_name` is chosen so `Hospital_Custom_ID` yields a distinct code per
# hospital: two words -> words[0][:2] + words[1][0]. "Alpha Hospital" -> ALH,
# "Beta Hospital" -> BEH. Different codes mean the two never share a serial.

HOSPITALS = (
	{
		"key": "alpha",
		"customer_name": "Alpha Hospital",
		"expect_customer": "TST-ALH-01",
		"district": "Alphaville",
		"admin": {"email": "tst-admin-alpha@example.com", "first": "Asha", "last": "Alpha"},
		"doctor": {
			"email": "tst-doctor-alpha@example.com",
			"first": "Anil",
			"last": "Alvares",
			# Doctor_Custom_ID, 2-part name: name[0][:2] + name[1][0], upper.
			"expect_code": "ANA",
			"qualification": "MD, DM (Haematology)",
		},
		"patients": (
			{"first": "Padma", "last": "Alphatest", "sex": "Female"},
			{"first": "Pranav", "last": "Alphatest", "sex": "Male"},
			{"first": "Priya", "last": "Alphatest", "sex": "Female"},
		),
	},
	{
		"key": "beta",
		"customer_name": "Beta Hospital",
		"expect_customer": "TST-BEH-01",
		"district": "Betatown",
		"admin": {"email": "tst-admin-beta@example.com", "first": "Bela", "last": "Beta"},
		"doctor": {
			"email": "tst-doctor-beta@example.com",
			"first": "Bimal",
			"last": "Bose",
			"expect_code": "BIB",
			"qualification": "MBBS, MD (Oncology)",
		},
		"patients": (
			{"first": "Qamar", "last": "Betatest", "sex": "Male"},
			{"first": "Qudsia", "last": "Betatest", "sex": "Female"},
			{"first": "Quentin", "last": "Betatest", "sex": "Male"},
		),
	},
)

PATIENT_HOSPITAL_FIELD = "custom_hospital_name_patient_treatment__hospital"
PATIENT_DOCTOR_FIELD = "custom_treating_physician_name"


# --- manifest -------------------------------------------------------------


class Manifest:
	"""The list cleanup is allowed to act on.

	Written after every single insert rather than once at the end. If the run
	dies halfway, what it already created is still on the list and still
	removable; a manifest assembled only on success would strand exactly the
	records a failed run left behind.
	"""

	def __init__(self, path: str, site: str):
		self.path = path
		self.records: list[dict] = []
		self.meta = {
			"site": site,
			"created_by": "cellos_backend.tests.fixtures.seed_dummy_data",
			"created_at": frappe.utils.now(),
			"prefix": PREFIX,
		}

	def add(self, doctype: str, name: str, docstatus: int = 0, note: str = "") -> None:
		self.records.append(
			{
				"doctype": doctype,
				"name": name,
				"docstatus": docstatus,
				"note": note,
				"at": frappe.utils.now(),
				# The row's own `modified`, not the wall clock. Cleanup decides
				# "edited by somebody else" by comparing against this exact
				# value, so it must come from the record, not from the moment
				# the manifest happened to be written - those differ by
				# milliseconds and a submit lands in between.
				"modified": self._modified(doctype, name),
			}
		)
		self.flush()

	@staticmethod
	def _modified(doctype: str, name: str) -> str:
		return str(frappe.db.get_value(doctype, name, "modified") or "")

	def mark_submitted(self, doctype: str, name: str) -> None:
		"""Record the submit, including the `modified` it just bumped.

		Submitting is part of seeding, not an edit by a third party. Without
		refreshing `modified` here, cleanup would see the submit as somebody
		else's change and refuse to remove the record - permanently.
		"""
		for row in self.records:
			if row["doctype"] == doctype and row["name"] == name:
				row["docstatus"] = 1
				row["modified"] = self._modified(doctype, name)

	def flush(self) -> None:
		payload = {"meta": self.meta, "records": self.records}
		tmp = self.path + ".tmp"
		with open(tmp, "w", encoding="utf-8") as fh:
			json.dump(payload, fh, indent=2, sort_keys=False)
		os.replace(tmp, self.path)


# --- preflight ------------------------------------------------------------


def _preflight(site: str) -> None:
	"""Refuse to start if anything we mean to create is already there.

	Checked for every record whose name is predictable. The Hospital Facility
	hash is not predictable, so it is covered differently: a submitted facility
	already pointing at one of our hospitals would mean a previous run was not
	cleaned up, and that is checked too.
	"""
	clashes = []

	if os.path.exists(manifest_path()):
		# An empty manifest is what a failed run leaves behind: it flushed the
		# header, then rolled back before creating anything. That is not a
		# previous seed to protect, so a retry is allowed to replace it. A
		# manifest with records in it still blocks.
		try:
			with open(manifest_path(), encoding="utf-8") as fh:
				previous = json.load(fh).get("records", [])
		except (OSError, ValueError):
			previous = [{"doctype": "?", "name": "unreadable manifest"}]

		if previous:
			clashes.append(
				"a manifest at %s already lists %d record(s) - a previous seed "
				"was not cleaned up. Run cleanup_dummy_data first, or move the "
				"file aside." % (manifest_path(), len(previous))
			)

	for spec in HOSPITALS:
		customer = spec["expect_customer"]
		if frappe.db.exists("Customer", customer):
			clashes.append("Customer %s already exists" % customer)

		for role_key in ("admin", "doctor"):
			email = spec[role_key]["email"]
			if frappe.db.exists("User", email):
				clashes.append("User %s already exists" % email)

		profile = "%s-%s-001" % (customer, spec["doctor"]["expect_code"])
		if frappe.db.exists("Healthcare Professional Profile", profile):
			clashes.append("Healthcare Professional Profile %s already exists" % profile)

		if frappe.db.exists("Hospital Facility", {"hospital_name": customer}):
			clashes.append("A Hospital Facility already points at %s" % customer)

		for index in range(1, len(spec["patients"]) + 1):
			patient = "%s-%02d" % (customer, index)
			if frappe.db.exists("Patient", patient):
				clashes.append("Patient %s already exists" % patient)

	if clashes:
		raise AlreadyExists(
			"Refusing to seed %s. %d clash(es):\n  - %s"
			% (site, len(clashes), "\n  - ".join(clashes))
		)


def _expect(doctype: str, actual: str, expected: str) -> None:
	"""Stop if the server named a record something other than we predicted.

	Not pedantry. The prediction encodes our reading of the naming Server
	Script; if it is wrong, the record is not TST- prefixed, cleanup cannot
	find it by pattern, and continuing would scatter more of them.
	"""
	if actual != expected:
		raise AlreadyExists(
			"%s was named %r but %r was predicted from the naming Server "
			"Script. Stopping: the prefix cannot be relied on. The manifest "
			"records what was created so far, so cleanup can still remove it."
			% (doctype, actual, expected)
		)


# --- builders -------------------------------------------------------------


def _say(message: str) -> None:
	print("  %s" % message)


def _create_user(spec: dict, roles: tuple[str, ...], manifest: Manifest) -> str:
	"""A new user with no welcome mail and no password set."""
	email = spec["email"]

	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": spec["first"],
			"last_name": spec["last"],
			"send_welcome_email": 0,
			"user_type": "System User",
			"roles": [{"role": role} for role in roles],
		}
	)
	user.flags.no_welcome_mail = True
	user.flags.ignore_welcome_mail = True
	user.insert(ignore_permissions=True)

	manifest.add("User", user.name, note="roles: %s" % ", ".join(roles))
	_say("User %s (%s)" % (user.name, ", ".join(roles)))
	return user.name


def _create_hospital(spec: dict, manifest: Manifest) -> str:
	"""A Customer in the Hospital group, named by the server's own script."""
	doc = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": spec["customer_name"],
			"customer_group": "Hospital",
			"customer_type": "Company",
			# Drives segment 1 of the generated id. Must not be "Referral" in
			# custom_type or the script prefixes R- instead.
			"custom_hospital_branch": BRANCH_CODE,
			"custom_district": spec["district"],
			# The mandatory chain on this site, in the order it unlocks:
			# custom_hospital_type is reqd; "Domestic" then makes
			# custom_hospital_subtype reqd; "Public" then makes
			# custom_public_subtype reqd. Matched to what real hospitals here
			# carry (Domestic / Public / Government Hospital / Unregistered)
			# rather than taking the International shortcut, which would skip
			# the chain but not resemble the data.
			"custom_hospital_type": "Domestic",
			"custom_hospital_subtype": "Public",
			"custom_public_subtype": "Government Hospital",
			"gst_category": "Unregistered",
		}
	)
	doc.insert(ignore_permissions=True)
	manifest.add("Customer", doc.name, note="customer_group=Hospital")
	_expect("Customer", doc.name, spec["expect_customer"])
	_say("Customer %s (%s)" % (doc.name, spec["customer_name"]))
	return doc.name


def _create_profile(hospital: str, spec: dict, user: str, manifest: Manifest) -> str:
	"""A clinician profile, created then submitted. Submitted is the grant."""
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
	manifest.add("Healthcare Professional Profile", doc.name, note="draft, about to submit")
	_expect(
		"Healthcare Professional Profile",
		doc.name,
		"%s-%s-001" % (hospital, spec["expect_code"]),
	)

	doc.submit()
	manifest.mark_submitted("Healthcare Professional Profile", doc.name)
	manifest.flush()
	_say("Healthcare Professional Profile %s submitted" % doc.name)
	return doc.name


def _create_facility(hospital: str, admin_spec: dict, manifest: Manifest) -> str:
	"""A facility naming the admin as its point of contact, then submitted.

	Every `reqd` field is filled with a plausible dummy. They are not
	decoration: the submit fails without them, and an unsubmitted facility
	grants the Hospital Admin no scope at all.

	The name is a Frappe hash - this doctype has no naming rule - so it cannot
	carry the TST- prefix. The manifest is how cleanup finds it.
	"""
	facility_option = _ensure_master(
		"facilities available in the hospital",
		"facilities_available_in_the_hospital",
		"Day Care",
		manifest,
	)
	lab_option = _ensure_master(
		"inhouse laboratory facility",
		"inhouse_laboratory_facility",
		"Complete Blood Count",
		manifest,
	)

	doc = frappe.get_doc(
		{
			"doctype": "Hospital Facility",
			"hospital_name": hospital,
			"does_the_hospital_have_a_functional_icu": "Yes",
			"location_of_icu_in_the_hospital": "Block A, Level 3",
			"location_of_the_inpatient_facility_in_the_hospital": "Block A, Level 4",
			"location_of_the_outpatient_facility_in_the_hospital": "Block B, Level 1",
			"does_the_hospital_have_a_bmt_unit": "Yes",
			"number_of_bmt_beds_in_the_hospital": 4,
			"a_dedicated_unit_or_ward": "Yes",
			"availability_of_inpatient_and_isolation_wards": "Yes",
			"24hour_pharmacy_with_access_to_medications": "Yes",
			"pharmacy_with_prompt_access_to_medications_adequate": "Yes",
			"does_the_hospital_have_refrigerator_with_a_temperature_monitor": "Yes",
			# Second, near-identically named reqd field (double underscore).
			"does_the_hospital_have__refrigerator_with_a_temperature_monitor": "Yes",
			"please_specify_the_capacity_of_the_refrigerator": "200 L",
			"capacity_of_the_refrigerator": "200 L",
			"does_the_hospital_have_a_water_bath": "Yes",
			"laboratory_facility_available": "Inhouse",
			"laboratory_facility_is_accredited_by": "NABL",
			"choose_the_facilities_available_in_the_hospital": [
				{"facilities_available_in_the_hospital": facility_option}
			],
			"choose_the_available_tests_in_the_inhouse_laboratory_facility": [
				{"inhouse_laboratory_facility": lab_option}
			],
			"mention_the_location_of_the_cell_collection_facility": "Block C, Level 2",
			"mention": "Apheresis Suite 1",
			"is": "Yes",
			"id": "Yes",
			"does": "Yes",
			"if_yes_please_mention_the_sop_number": "SOP-TST-001",
			# The row that grants the Hospital Admin their scope.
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
	manifest.add(
		"Hospital Facility",
		doc.name,
		note="hash-named (doctype has no naming rule); hospital_name=%s" % hospital,
	)

	doc.submit()
	manifest.mark_submitted("Hospital Facility", doc.name)
	manifest.flush()
	_say("Hospital Facility %s submitted (hospital %s)" % (doc.name, hospital))
	return doc.name


def _ensure_master(doctype: str, fieldname: str, value: str, manifest: Manifest) -> str:
	"""A single-field master row the facility needs.

	The only place an existing record is reused rather than created - and it is
	reused read-only, never edited. These are shared lookup values ("Day Care");
	creating a second copy is impossible, since the doctype is named after the
	value. A row we did not create is not added to the manifest, so cleanup
	will not remove a value other hospitals depend on.
	"""
	if frappe.db.exists(doctype, value):
		_say("%s %r already present - reused, not modified" % (doctype, value))
		return value

	doc = frappe.get_doc({"doctype": doctype, fieldname: value})
	doc.insert(ignore_permissions=True)
	manifest.add(doctype, doc.name, note="lookup value created by this seed")
	_say("%s %r created" % (doctype, doc.name))
	return doc.name


def _create_patient(hospital: str, doctor: str, spec: dict, index: int,
					manifest: Manifest) -> str:
	"""One patient, linked to its hospital and its clinician."""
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
	manifest.add("Patient", doc.name, note="hospital=%s doctor=%s" % (hospital, doctor))
	_expect("Patient", doc.name, "%s-%02d" % (hospital, index))
	_say("Patient %s (%s %s)" % (doc.name, spec["first"], spec["last"]))
	return doc.name


# --- entry point ----------------------------------------------------------


def run() -> dict:
	"""Build both hospitals. Returns the manifest contents."""
	site = _assert_allowed_site()

	# Belt and braces on top of per-user no_welcome_mail: this suppresses every
	# outgoing mail for the duration, including notifications and assignment
	# alerts that a document event might queue.
	frappe.flags.mute_emails = True

	frappe.set_user("Administrator")

	print("seed_dummy_data on %s" % site)
	print("emails muted: %s" % frappe.flags.mute_emails)

	print("\n--- preflight: nothing we create may already exist ---")
	_preflight(site)
	print("  clean: no clashes")

	manifest = Manifest(manifest_path(), site)

	try:
		for spec in HOSPITALS:
			print("\n--- %s (expecting %s) ---" % (spec["customer_name"], spec["expect_customer"]))

			hospital = _create_hospital(spec, manifest)
			admin = _create_user(spec["admin"], ("Hospital Admin",), manifest)
			doctor_user = _create_user(spec["doctor"], ("Doctor",), manifest)

			profile = _create_profile(hospital, spec["doctor"], doctor_user, manifest)
			facility = _create_facility(hospital, spec["admin"], manifest)

			for index, patient_spec in enumerate(spec["patients"], start=1):
				_create_patient(hospital, profile, patient_spec, index, manifest)

			_say("facility %s, profile %s" % (facility, profile))
			_say("admin %s, doctor %s" % (admin, doctor_user))
	except Exception:
		# The manifest is already on disk - every insert flushed it - so the
		# partial run is removable. Roll back the open transaction so nothing
		# half-written is committed, then let the error surface.
		manifest.flush()
		frappe.db.rollback()
		print("\nFAILED. Rolled back. Manifest written to %s" % manifest.path)
		print("Anything already committed by an earlier statement is listed there.")
		raise

	frappe.db.commit()

	print("\n--- created %d records ---" % len(manifest.records))
	for row in manifest.records:
		print("  %-32s %-28s docstatus=%s" % (row["doctype"], row["name"], row["docstatus"]))
	print("\nManifest: %s" % manifest.path)

	return {"meta": manifest.meta, "records": manifest.records}
