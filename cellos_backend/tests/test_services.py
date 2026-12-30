"""Service-layer tests with repo mocked.

No bench, no database, no site. `frappe` is imported only for its exception
classes; everything the services read off it (session user, roles) is replaced
by a stub, and every repo call is a mock. What is under test is the scope
checking and the shaping, not the SQL.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from cellos_backend.services import dashboard
from cellos_backend.services import pmo as pmo_service
from cellos_backend.repo import directory as directory_module
from cellos_backend.services import scope as scope_service


class FakeFrappe:
	"""Just enough frappe for the service layer, with the real exceptions."""

	PermissionError = frappe.PermissionError
	ValidationError = frappe.ValidationError

	def __init__(self, user, roles):
		self.session = SimpleNamespace(user=user)
		self._roles = list(roles)

	def get_roles(self, user=None):
		return list(self._roles)


def _patch_scope(user, roles, profiles=(), contacts=(), doctor=None):
	"""Patch the scope module: stub frappe, mock both repos it touches."""
	scope_repo = mock.Mock()
	scope_repo.hospitals_from_profiles.return_value = list(profiles)
	scope_repo.hospitals_from_facility_contacts.return_value = list(contacts)

	directory_repo = mock.Mock()
	directory_repo.get_doctor.return_value = doctor

	return (
		mock.patch.object(scope_service, "frappe", FakeFrappe(user, roles)),
		mock.patch.object(scope_service, "scope_repo", scope_repo),
		mock.patch.object(scope_service, "directory_repo", directory_repo),
		scope_repo,
		directory_repo,
	)


class ScopeResolutionTest(unittest.TestCase):
	def _resolve(self, user, roles, profiles=(), contacts=()):
		p1, p2, p3, scope_repo, _ = _patch_scope(user, roles, profiles, contacts)
		with p1, p2, p3:
			return scope_service.current_scope(), scope_repo

	def test_administrator_is_unrestricted(self):
		scope, repo = self._resolve("Administrator", [])
		self.assertEqual(scope.level, "all")
		self.assertFalse(scope.is_restricted)
		# An unrestricted caller never needs its hospitals looked up.
		repo.hospitals_from_profiles.assert_not_called()

	def test_system_manager_is_unrestricted(self):
		scope, _ = self._resolve("a@example.com", ["System Manager"])
		self.assertEqual(scope.level, "all")

	def test_hospital_admin_merges_profiles_and_facility_contacts(self):
		scope, repo = self._resolve(
			"ha@example.com", ["Hospital Admin"], profiles=["H1"], contacts=["H2"]
		)
		self.assertEqual(scope.level, "hospital_admin")
		self.assertEqual(set(scope.hospitals), {"H1", "H2"})
		repo.hospitals_from_facility_contacts.assert_called_once_with("ha@example.com")

	def test_hospital_admin_does_not_duplicate_a_shared_hospital(self):
		scope, _ = self._resolve(
			"ha@example.com", ["Hospital Admin"], profiles=["H1"], contacts=["H1"]
		)
		self.assertEqual(scope.hospitals, ("H1",))

	def test_doctor_uses_profiles_only(self):
		scope, repo = self._resolve(
			"dr@example.com", ["Doctor"], profiles=["H1"], contacts=["H9"]
		)
		self.assertEqual(scope.level, "doctor")
		self.assertEqual(scope.hospitals, ("H1",))
		repo.hospitals_from_facility_contacts.assert_not_called()

	def test_an_unrecognised_role_is_refused_not_emptied(self):
		p1, p2, p3, _, _ = _patch_scope("x@example.com", ["Sales User"])
		with p1, p2, p3, self.assertRaises(frappe.PermissionError):
			scope_service.current_scope()

	def test_a_hospital_admin_with_no_hospitals_gets_an_empty_scope(self):
		scope, _ = self._resolve("ha@example.com", ["Hospital Admin"])
		self.assertEqual(scope.hospitals, ())
		self.assertTrue(scope.is_restricted)


class VisibleNamesTest(unittest.TestCase):
	def test_unrestricted_means_none_not_empty_list(self):
		scope = scope_service.Scope(user="u", level="all")
		self.assertIsNone(scope_service.visible_hospital_names(scope))

	def test_restricted_with_no_hospitals_is_an_empty_list(self):
		scope = scope_service.Scope(user="u", level="doctor", hospitals=())
		self.assertEqual(scope_service.visible_hospital_names(scope), [])


class AssertHospitalTest(unittest.TestCase):
	def test_unrestricted_allows_anything(self):
		scope = scope_service.Scope(user="u", level="all")
		self.assertEqual(scope_service.assert_hospital(scope, "ANY"), "ANY")

	def test_in_scope_hospital_is_allowed(self):
		scope = scope_service.Scope(user="u", level="hospital_admin", hospitals=("H1",))
		self.assertEqual(scope_service.assert_hospital(scope, "H1"), "H1")

	def test_another_hospital_is_refused(self):
		scope = scope_service.Scope(user="u", level="hospital_admin", hospitals=("H1",))
		with self.assertRaises(frappe.PermissionError):
			scope_service.assert_hospital(scope, "H2")

	def test_a_missing_hospital_is_a_bad_request(self):
		scope = scope_service.Scope(user="u", level="all")
		with self.assertRaises(frappe.ValidationError):
			scope_service.assert_hospital(scope, "")


class AssertDoctorTest(unittest.TestCase):
	def _run(self, scope, doctor_name, profile):
		p1, p2, p3, _, directory_repo = _patch_scope("u", ["Doctor"], doctor=profile)
		with p1, p2, p3:
			return scope_service.assert_doctor(scope, doctor_name), directory_repo

	def test_unknown_doctor_is_a_bad_request(self):
		scope = scope_service.Scope(user="u", level="all")
		with self.assertRaises(frappe.ValidationError):
			self._run(scope, "DOC-404", None)

	def test_doctor_at_another_hospital_is_refused(self):
		scope = scope_service.Scope(user="u", level="hospital_admin", hospitals=("H1",))
		with self.assertRaises(frappe.PermissionError):
			self._run(scope, "DOC-1", {"name": "DOC-1", "customer": "H2"})

	def test_doctor_at_an_in_scope_hospital_is_allowed(self):
		scope = scope_service.Scope(user="u", level="hospital_admin", hospitals=("H1",))
		profile, _ = self._run(scope, "DOC-1", {"name": "DOC-1", "customer": "H1"})
		self.assertEqual(profile["name"], "DOC-1")

	def test_a_doctor_with_no_hospital_is_refused_when_restricted(self):
		scope = scope_service.Scope(user="u", level="doctor", hospitals=("H1",))
		with self.assertRaises(frappe.PermissionError):
			self._run(scope, "DOC-1", {"name": "DOC-1", "customer": None})

	def test_a_doctor_with_no_hospital_is_visible_to_an_admin(self):
		scope = scope_service.Scope(user="u", level="all")
		profile, _ = self._run(scope, "DOC-1", {"name": "DOC-1", "customer": None})
		self.assertEqual(profile["name"], "DOC-1")

	def test_a_missing_doctor_argument_is_a_bad_request(self):
		scope = scope_service.Scope(user="u", level="all")
		with self.assertRaises(frappe.ValidationError):
			self._run(scope, "", None)


class _DashboardCase(unittest.TestCase):
	"""Shared wiring: a scope plus mocked dashboard repos."""

	def _enter(self, user, roles, profiles=(), contacts=(), doctor=None):
		self.patients_repo = mock.Mock()
		self.patients_repo.PHYSICIAN_FIELD = "custom_treating_physician_name"
		self.directory_repo = mock.Mock()
		# Real constant, not a Mock attribute: the service reads the field name
		# off the repo and would otherwise look up a Mock key.
		self.directory_repo.FUNDING_FIELD = directory_module.FUNDING_FIELD
		self.directory_repo.normalise_hospital_name = (
			directory_module.normalise_hospital_name
		)
		# No existing hospitals unless a test says otherwise.
		self.directory_repo.existing_hospital_names.return_value = {}
		self.directory_repo.get_doctor.return_value = doctor

		p1, p2, p3, self.scope_repo, self.scope_directory = _patch_scope(
			user, roles, profiles, contacts, doctor
		)
		self._patches = [
			p1,
			p2,
			p3,
			mock.patch.object(dashboard, "patients_repo", self.patients_repo),
			mock.patch.object(dashboard, "directory_repo", self.directory_repo),
		]
		for p in self._patches:
			p.start()
		self.addCleanup(lambda: [p.stop() for p in self._patches])


class ListHospitalsTest(_DashboardCase):
	def test_unrestricted_caller_asks_for_everything(self):
		self._enter("Administrator", [])
		self.directory_repo.list_hospitals.return_value = [{"name": "H1"}, {"name": "H2"}]
		out = dashboard.list_hospitals()
		self.directory_repo.list_hospitals.assert_called_once_with(None)
		self.assertEqual(out["access"], "all")
		self.assertEqual(out["total"], 2)

	def test_restricted_caller_asks_only_for_its_own(self):
		self._enter("ha@example.com", ["Hospital Admin"], profiles=["H1"])
		self.directory_repo.list_hospitals.return_value = [{"name": "H1"}]
		out = dashboard.list_hospitals()
		self.directory_repo.list_hospitals.assert_called_once_with(["H1"])
		self.assertEqual(out["access"], "hospital_admin")


class HospitalMetricsTest(_DashboardCase):
	def test_counts_come_from_the_three_definitions(self):
		self._enter("Administrator", [])
		self.patients_repo.patient_names.return_value = ["P1", "P2", "P3"]
		self.patients_repo.count_patients_with_leukapheresis.return_value = 2
		self.patients_repo.count_infusions.return_value = 5

		out = dashboard.hospital_metrics("H1")

		self.assertEqual(out, {
			"hospital": "H1",
			"patients": 3,
			"leukapheresis": 2,
			"infusions": 5,
		})
		# Patient ids fetched once, then reused for the infusion count.
		self.patients_repo.patient_names.assert_called_once_with(hospital="H1")
		self.patients_repo.count_infusions.assert_called_once_with(["P1", "P2", "P3"])

	def test_a_hospital_outside_the_scope_is_refused_before_any_query(self):
		self._enter("ha@example.com", ["Hospital Admin"], profiles=["H1"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.hospital_metrics("H2")
		self.patients_repo.patient_names.assert_not_called()


class ListDoctorsTest(_DashboardCase):
	def _wire(self):
		self.directory_repo.list_doctors.return_value = [
			{"name": "DOC-1", "name1": "A"},
			{"name": "DOC-2", "name1": "B"},
			{"name": "DOC-3", "name1": "C"},
		]
		self.patients_repo.patient_rows.return_value = [
			{"name": "P1", "custom_treating_physician_name": "DOC-1"},
			{"name": "P2", "custom_treating_physician_name": "DOC-1"},
			{"name": "P3", "custom_treating_physician_name": "DOC-2"},
			{"name": "P4", "custom_treating_physician_name": None},
		]
		self.patients_repo.inbound_rows.return_value = [
			{"name": "IB-1", "patient": "P1"},
			{"name": "IB-2", "patient": "P1"},
			{"name": "IB-3", "patient": "P3"},
		]
		self.patients_repo.supply_chain_intimation_rows.return_value = [
			{"name": "SC-1", "patient_id": "P2"},
			{"name": "SC-2", "patient_id": "P3"},
		]

	def test_counts_are_attributed_to_the_right_doctor(self):
		self._enter("Administrator", [])
		self._wire()
		items = {d["name"]: d for d in dashboard.list_doctors("H1")["items"]}

		self.assertEqual(items["DOC-1"]["patients"], 2)
		self.assertEqual(items["DOC-1"]["inbound"], 2)
		self.assertEqual(items["DOC-1"]["infusion_intimations"], 1)

		self.assertEqual(items["DOC-2"]["patients"], 1)
		self.assertEqual(items["DOC-2"]["inbound"], 1)
		self.assertEqual(items["DOC-2"]["infusion_intimations"], 1)

	def test_a_doctor_with_no_patients_reports_zeroes(self):
		self._enter("Administrator", [])
		self._wire()
		items = {d["name"]: d for d in dashboard.list_doctors("H1")["items"]}
		self.assertEqual(items["DOC-3"]["patients"], 0)
		self.assertEqual(items["DOC-3"]["inbound"], 0)
		self.assertEqual(items["DOC-3"]["infusion_intimations"], 0)

	def test_the_linked_reads_happen_once_for_all_doctors(self):
		self._enter("Administrator", [])
		self._wire()
		dashboard.list_doctors("H1")
		# Three doctors, but still one read each - not one read per doctor.
		self.assertEqual(self.patients_repo.inbound_rows.call_count, 1)
		self.assertEqual(self.patients_repo.supply_chain_intimation_rows.call_count, 1)
		self.assertEqual(self.patients_repo.patient_rows.call_count, 1)

	def test_patients_of_an_unassigned_physician_are_not_attributed(self):
		self._enter("Administrator", [])
		self._wire()
		out = dashboard.list_doctors("H1")
		self.assertEqual(sum(d["patients"] for d in out["items"]), 3)

	def test_another_hospital_is_refused(self):
		self._enter("ha@example.com", ["Hospital Admin"], profiles=["H1"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_doctors("H2")
		self.directory_repo.list_doctors.assert_not_called()


class ListPatientsTest(_DashboardCase):
	def _wire(self):
		self.patients_repo.patient_names.return_value = ["P1", "P2", "P3"]
		self.patients_repo.count_clinically_feasible.return_value = 2
		self.patients_repo.count_enrolled.return_value = 1
		self.patients_repo.count_scheduled.return_value = 2
		self.patients_repo.list_patients_page.return_value = [
			{"name": "P1", "patient_name": "Alpha", "sex": "Female"},
			{"name": "P2", "patient_name": "Beta", "sex": "Male"},
		]
		self.patients_repo.latest_leukapheresis_dates.return_value = {"P1": "2026-03-04"}
		self.patients_repo.pipeline_docs.return_value = {
			"P1": {"baseline": [{"name": "BA-1", "docstatus": 1}]},
			"P2": {},
		}

	def test_envelope_shape(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		out = dashboard.list_patients("DOC-1", page=1, page_size=20)

		self.assertEqual(out["total"], 3)
		self.assertEqual(out["page"], 1)
		self.assertEqual(out["page_size"], 20)
		self.assertEqual(
			out["kpis"],
			{"total": 3, "clinical_feasible": 2, "enrolled": 1, "scheduled": 2},
		)
		self.assertEqual(len(out["items"]), 2)

	def test_kpis_describe_the_cohort_not_the_page(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		out = dashboard.list_patients("DOC-1", page=1, page_size=2)
		# Two rows on the page, three in the cohort.
		self.assertEqual(len(out["items"]), 2)
		self.assertEqual(out["kpis"]["total"], 3)

	def test_leukapheresis_date_is_attached_or_none(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		items = {i["name"]: i for i in dashboard.list_patients("DOC-1")["items"]}
		self.assertEqual(items["P1"]["leukapheresis_date"], "2026-03-04")
		self.assertIsNone(items["P2"]["leukapheresis_date"])

	def test_pipeline_is_resolved_per_patient(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		items = {i["name"]: i for i in dashboard.list_patients("DOC-1")["items"]}

		# P1 has a submitted baseline, so slot booking is open for it.
		self.assertEqual(items["P1"]["pipeline"]["baseline"]["state"], "submitted")
		self.assertEqual(items["P1"]["pipeline"]["slot_booking"]["state"], "add")
		# P2 has nothing, so slot booking is still locked.
		self.assertEqual(items["P2"]["pipeline"]["baseline"]["state"], "add")
		self.assertEqual(items["P2"]["pipeline"]["slot_booking"]["state"], "locked")

	def test_paging_is_translated_to_an_offset(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		dashboard.list_patients("DOC-1", page=3, page_size=10)
		self.patients_repo.list_patients_page.assert_called_once_with(
			hospital=None, doctor="DOC-1", limit_start=20, page_length=10, hospitals=None
		)

	def test_page_size_is_clamped(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		out = dashboard.list_patients("DOC-1", page=0, page_size=10_000)
		self.assertEqual(out["page"], 1)
		self.assertEqual(out["page_size"], dashboard.MAX_PAGE_SIZE)

	def test_rubbish_paging_falls_back_to_defaults(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		out = dashboard.list_patients("DOC-1", page="abc", page_size="xyz")
		self.assertEqual(out["page"], 1)
		self.assertEqual(out["page_size"], dashboard.DEFAULT_PAGE_SIZE)

	def test_a_doctor_at_another_hospital_is_refused_before_any_query(self):
		self._enter(
			"ha@example.com",
			["Hospital Admin"],
			profiles=["H1"],
			doctor={"name": "DOC-9", "customer": "H2"},
		)
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_patients("DOC-9")
		self.patients_repo.patient_names.assert_not_called()
		self.patients_repo.list_patients_page.assert_not_called()

	def test_bulk_reads_do_not_scale_with_page_size(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		dashboard.list_patients("DOC-1")
		# One call each, whatever the page holds.
		self.assertEqual(self.patients_repo.latest_leukapheresis_dates.call_count, 1)
		self.assertEqual(self.patients_repo.pipeline_docs.call_count, 1)
		self.patients_repo.pipeline_docs.assert_called_once_with(["P1", "P2"])


class CrossHospitalLeakTest(_DashboardCase):
	"""A doctor can treat patients at more than one hospital.

	Checking only the doctor would then let a Hospital Admin read patients at a
	hospital they have no access to, by naming a doctor who works at both. The
	patient query has to carry the caller scope as well.
	"""

	def _wire(self):
		self.patients_repo.patient_names.return_value = ["P1"]
		self.patients_repo.count_clinically_feasible.return_value = 0
		self.patients_repo.count_enrolled.return_value = 0
		self.patients_repo.count_scheduled.return_value = 0
		self.patients_repo.list_patients_page.return_value = [
			{"name": "P1", "patient_name": "In Scope", "sex": "Female"}
		]
		self.patients_repo.latest_leukapheresis_dates.return_value = {}
		self.patients_repo.pipeline_docs.return_value = {"P1": {}}

	def test_the_cohort_query_carries_the_caller_hospitals(self):
		self._enter(
			"ha@example.com",
			["Hospital Admin"],
			profiles=["H1"],
			doctor={"name": "DOC-1", "customer": "H1"},
		)
		self._wire()
		dashboard.list_patients("DOC-1")
		self.patients_repo.patient_names.assert_called_once_with(
			doctor="DOC-1", hospitals=["H1"]
		)

	def test_the_page_query_carries_the_caller_hospitals(self):
		self._enter(
			"ha@example.com",
			["Hospital Admin"],
			profiles=["H1"],
			doctor={"name": "DOC-1", "customer": "H1"},
		)
		self._wire()
		dashboard.list_patients("DOC-1")
		_, kwargs = self.patients_repo.list_patients_page.call_args
		self.assertEqual(kwargs["hospitals"], ["H1"])

	def test_the_feasibility_kpi_carries_the_caller_hospitals(self):
		self._enter(
			"ha@example.com",
			["Hospital Admin"],
			profiles=["H1"],
			doctor={"name": "DOC-1", "customer": "H1"},
		)
		self._wire()
		dashboard.list_patients("DOC-1")
		self.patients_repo.count_clinically_feasible.assert_called_once_with(
			doctor="DOC-1", hospitals=["H1"]
		)

	def test_an_admin_is_not_narrowed(self):
		self._enter("Administrator", [], doctor={"name": "DOC-1", "customer": "H1"})
		self._wire()
		dashboard.list_patients("DOC-1")
		self.patients_repo.patient_names.assert_called_once_with(
			doctor="DOC-1", hospitals=None
		)

	def test_a_doctor_at_two_hospitals_only_exposes_the_permitted_one(self):
		"""End to end through the repo filter builder, not just the kwarg."""
		from cellos_backend.repo import patients as real_repo

		filters = real_repo._scope_filters(doctor="DOC-1", hospitals=["H1"])
		self.assertIn([real_repo.PHYSICIAN_FIELD, "=", "DOC-1"], filters)
		self.assertIn([real_repo.HOSPITAL_FIELD, "in", ["H1"]], filters)

	def test_an_empty_scope_matches_nothing_rather_than_everything(self):
		from cellos_backend.repo import patients as real_repo

		filters = real_repo._scope_filters(doctor="DOC-1", hospitals=[])
		self.assertIn([real_repo.HOSPITAL_FIELD, "in", []], filters)

	def test_no_hospital_filter_when_unrestricted(self):
		from cellos_backend.repo import patients as real_repo

		filters = real_repo._scope_filters(doctor="DOC-1", hospitals=None)
		self.assertEqual(filters, [[real_repo.PHYSICIAN_FIELD, "=", "DOC-1"]])


class DoctorBlockTest(_DashboardCase):
	def test_the_header_identity_is_returned(self):
		self._enter(
			"Administrator",
			[],
			doctor={
				"name": "DOC-1",
				"name1": "Who",
				"salutation": "Dr.",
				"customer": "H1",
			},
		)
		self.directory_repo.get_hospital_name.return_value = "Hospital One"
		self.patients_repo.patient_names.return_value = []
		self.patients_repo.count_clinically_feasible.return_value = 0
		self.patients_repo.count_enrolled.return_value = 0
		self.patients_repo.count_scheduled.return_value = 0
		self.patients_repo.list_patients_page.return_value = []
		self.patients_repo.latest_leukapheresis_dates.return_value = {}
		self.patients_repo.pipeline_docs.return_value = {}

		out = dashboard.list_patients("DOC-1")
		self.assertEqual(
			out["doctor"],
			{
				"id": "DOC-1",
				"display_name": "Dr. Who",
				"hospital_id": "H1",
				"hospital_name": "Hospital One",
			},
		)

	def test_display_name_falls_back_to_the_id(self):
		self._enter("Administrator", [], doctor={"name": "DOC-2", "customer": None})
		self.patients_repo.patient_names.return_value = []
		self.patients_repo.count_clinically_feasible.return_value = 0
		self.patients_repo.count_enrolled.return_value = 0
		self.patients_repo.count_scheduled.return_value = 0
		self.patients_repo.list_patients_page.return_value = []
		self.patients_repo.latest_leukapheresis_dates.return_value = {}
		self.patients_repo.pipeline_docs.return_value = {}

		out = dashboard.list_patients("DOC-2")
		self.assertEqual(out["doctor"]["display_name"], "DOC-2")
		self.assertIsNone(out["doctor"]["hospital_name"])


class CreateHospitalTest(_DashboardCase):
	VALID = {"customer_name": "Example Hospital", "custom_hospital_type": "Domestic"}

	def test_a_valid_payload_reaches_the_repo(self):
		self._enter("sales@example.com", ["Sales User", "System Manager"])
		self.directory_repo.create_hospital.return_value = {
			"name": "Example Hospital", "customer_name": "Example Hospital"
		}
		out = dashboard.create_hospital(dict(self.VALID))
		self.assertEqual(out, {"id": "Example Hospital", "name": "Example Hospital"})
		self.directory_repo.create_hospital.assert_called_once()

	def test_the_customer_group_is_not_the_callers_to_choose(self):
		"""Only whitelisted Customer fields are forwarded; group is forced in repo."""
		self._enter("sales@example.com", ["System Manager"])
		self.directory_repo.create_hospital.return_value = {"name": "H", "customer_name": "H"}
		dashboard.create_hospital(dict(self.VALID))
		sent = self.directory_repo.create_hospital.call_args[0][0]
		self.assertNotIn("customer_group", sent)

	def test_a_missing_name_is_rejected(self):
		self._enter("sales@example.com", ["System Manager"])
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({"custom_hospital_type": "Domestic"})
		self.directory_repo.create_hospital.assert_not_called()

	def test_a_blank_name_is_rejected(self):
		self._enter("sales@example.com", ["System Manager"])
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({"customer_name": "   ", "custom_hospital_type": "Domestic"})

	def test_an_unknown_hospital_type_is_rejected(self):
		self._enter("sales@example.com", ["System Manager"])
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({"customer_name": "H", "custom_hospital_type": "Martian"})
		self.directory_repo.create_hospital.assert_not_called()

	def test_an_unknown_customer_type_is_rejected(self):
		self._enter("sales@example.com", ["System Manager"])
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({**self.VALID, "customer_type": "Alien"})

	def test_funding_categories_must_be_a_list(self):
		self._enter("sales@example.com", ["System Manager"])
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital(
				{**self.VALID, directory_module.FUNDING_FIELD: "Self"}
			)

	def test_a_caller_with_no_scope_cannot_even_try(self):
		self._enter("nobody@example.com", ["Sales Operator"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.create_hospital(dict(self.VALID))
		self.directory_repo.create_hospital.assert_not_called()


class HospitalListCapabilityTest(_DashboardCase):
	"""can_create, and the funding picker that only the create form uses.

	The funding list used to be fetched unconditionally. On the live site that
	made the whole hospital list 403 for a Hospital Admin, who may read hospitals
	but not Funding Categories -- the one role the screen exists to serve. It is
	now skipped for callers who cannot open the form it feeds.
	"""

	def test_can_create_is_reported_from_frappe(self):
		self._enter("ha@example.com", ["Hospital Admin"], profiles=["H1"])
		self.directory_repo.list_hospitals.return_value = [{"name": "H1"}]
		self.directory_repo.can_create_hospital.return_value = False
		out = dashboard.list_hospitals()
		self.assertFalse(out["can_create"])

	def test_a_caller_who_cannot_create_is_not_charged_the_funding_lookup(self):
		self._enter("ha@example.com", ["Hospital Admin"], profiles=["H1"])
		self.directory_repo.list_hospitals.return_value = [{"name": "H1"}]
		self.directory_repo.can_create_hospital.return_value = False
		out = dashboard.list_hospitals()
		self.directory_repo.funding_categories.assert_not_called()
		self.assertEqual(out["funding_categories"], [])

	def test_a_caller_who_can_create_gets_the_funding_list(self):
		self._enter("sm@example.com", ["System Manager"])
		self.directory_repo.list_hospitals.return_value = [{"name": "H1"}]
		self.directory_repo.can_create_hospital.return_value = True
		self.directory_repo.funding_categories.return_value = ["Self", "Insurance"]
		out = dashboard.list_hospitals()
		self.directory_repo.funding_categories.assert_called_once()
		self.assertEqual(out["funding_categories"], ["Self", "Insurance"])

	def test_the_hospital_list_is_unaffected_by_the_funding_lookup(self):
		"""The list is the point; the picker is a detail and must not sink it."""
		self._enter("ha@example.com", ["Hospital Admin"], profiles=["H1"])
		self.directory_repo.list_hospitals.return_value = [{"name": "H1"}]
		self.directory_repo.can_create_hospital.return_value = False
		out = dashboard.list_hospitals()
		self.assertEqual(out["total"], 1)
		self.assertEqual([h["name"] for h in out["items"]], ["H1"])


class FundingCategoriesToleranceTest(unittest.TestCase):
	"""The repo-level half of the same fix.

	Several roles that may create a Customer still have no read permission on
	Funding Categories, so can_create alone was not enough: the refusal has to
	be absorbed where it happens.
	"""

	def test_a_refusal_becomes_an_empty_list(self):
		with mock.patch.object(
			directory_module,
			"guarded_get_list",
			side_effect=frappe.PermissionError("nope"),
		):
			self.assertEqual(directory_module.funding_categories(), [])

	def test_rows_are_returned_when_permitted(self):
		with mock.patch.object(
			directory_module,
			"guarded_get_list",
			return_value=[{"name": "Self"}, {"name": "Insurance"}],
		):
			self.assertEqual(directory_module.funding_categories(), ["Self", "Insurance"])

	def test_any_other_error_is_not_swallowed(self):
		"""Only the permission case is absorbed; a real fault must still surface."""
		with mock.patch.object(
			directory_module, "guarded_get_list", side_effect=RuntimeError("db down")
		):
			with self.assertRaises(RuntimeError):
				directory_module.funding_categories()


class HospitalNameRulesTest(_DashboardCase):
	"""A slash breaks routing; a near-duplicate name breaks the selector."""

	VALID = {"customer_name": "Example Hospital", "custom_hospital_type": "Domestic"}

	def _ready(self, existing=None):
		self._enter("admin@example.com", ["System Manager"])
		self.directory_repo.create_hospital.return_value = {
			"name": "Example Hospital",
			"customer_name": "Example Hospital",
		}
		if existing:
			self.directory_repo.existing_hospital_names.return_value = existing

	# --- slash ---------------------------------------------------------------

	def test_a_name_with_a_slash_is_refused(self):
		self._ready()
		with self.assertRaises(frappe.ValidationError) as caught:
			dashboard.create_hospital({**self.VALID, "customer_name": "Apollo / Nehru"})
		self.assertIn("cannot contain", str(caught.exception))
		self.directory_repo.create_hospital.assert_not_called()

	def test_a_slash_anywhere_counts(self):
		self._ready()
		for name in ("/Leading", "Trailing/", "Mid/dle"):
			with self.subTest(name=name):
				self.directory_repo.create_hospital.reset_mock()
				with self.assertRaises(frappe.ValidationError):
					dashboard.create_hospital({**self.VALID, "customer_name": name})
				self.directory_repo.create_hospital.assert_not_called()

	def test_a_backslash_is_still_allowed(self):
		"""Only the forward slash breaks the URL path; do not over-reject."""
		self._ready()
		dashboard.create_hospital({**self.VALID, "customer_name": "A\\B Hospital"})
		self.directory_repo.create_hospital.assert_called_once()

	# --- duplicates ----------------------------------------------------------

	def test_an_exact_duplicate_is_refused(self):
		self._ready({"example hospital": "EXAMPLE-01"})
		with self.assertRaises(frappe.ValidationError) as caught:
			dashboard.create_hospital(dict(self.VALID))
		self.assertIn("already exists", str(caught.exception))
		self.assertIn("EXAMPLE-01", str(caught.exception))
		self.directory_repo.create_hospital.assert_not_called()

	def test_a_duplicate_in_a_different_case_is_refused(self):
		self._ready({"example hospital": "EXAMPLE-01"})
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({**self.VALID, "customer_name": "EXAMPLE HOSPITAL"})

	def test_a_duplicate_with_extra_inner_spaces_is_refused(self):
		self._ready({"example hospital": "EXAMPLE-01"})
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({**self.VALID, "customer_name": "Example    Hospital"})

	def test_a_duplicate_with_surrounding_spaces_is_refused(self):
		self._ready({"example hospital": "EXAMPLE-01"})
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital({**self.VALID, "customer_name": "   Example Hospital   "})

	def test_a_genuinely_new_name_is_allowed(self):
		self._ready({"some other hospital": "OTHER-01"})
		dashboard.create_hospital(dict(self.VALID))
		self.directory_repo.create_hospital.assert_called_once()

	def test_the_check_is_made_before_anything_is_written(self):
		self._ready({"example hospital": "EXAMPLE-01"})
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_hospital(dict(self.VALID))
		self.directory_repo.create_hospital.assert_not_called()

	# --- what gets stored ----------------------------------------------------

	def test_inner_whitespace_is_collapsed_before_storing(self):
		"""Store what was checked, not a near-miss carrying a double space."""
		self._ready()
		dashboard.create_hospital({**self.VALID, "customer_name": "Example    Hospital"})
		sent = self.directory_repo.create_hospital.call_args[0][0]
		self.assertEqual(sent["customer_name"], "Example Hospital")

	def test_surrounding_whitespace_is_stripped_before_storing(self):
		self._ready()
		dashboard.create_hospital({**self.VALID, "customer_name": "  Example Hospital  "})
		sent = self.directory_repo.create_hospital.call_args[0][0]
		self.assertEqual(sent["customer_name"], "Example Hospital")

	def test_a_name_that_is_only_whitespace_is_a_missing_name(self):
		self._ready()
		with self.assertRaises(frappe.ValidationError) as caught:
			dashboard.create_hospital({**self.VALID, "customer_name": " \t "})
		self.assertIn("Missing required field", str(caught.exception))


class NormaliseHospitalNameTest(unittest.TestCase):
	"""The fold itself, independent of the service."""

	def test_case_is_folded(self):
		self.assertEqual(
			directory_module.normalise_hospital_name("APOLLO"),
			directory_module.normalise_hospital_name("apollo"),
		)

	def test_inner_runs_of_whitespace_collapse(self):
		self.assertEqual(
			directory_module.normalise_hospital_name("Apollo    Hospital"),
			directory_module.normalise_hospital_name("Apollo Hospital"),
		)

	def test_tabs_and_newlines_count_as_whitespace(self):
		self.assertEqual(
			directory_module.normalise_hospital_name("Apollo\tHospital"),
			"apollo hospital",
		)

	def test_surrounding_whitespace_is_dropped(self):
		self.assertEqual(
			directory_module.normalise_hospital_name("  Apollo Hospital  "),
			"apollo hospital",
		)

	def test_empty_and_none_fold_to_empty(self):
		self.assertEqual(directory_module.normalise_hospital_name(None), "")
		self.assertEqual(directory_module.normalise_hospital_name("   "), "")

	def test_distinct_names_stay_distinct(self):
		self.assertNotEqual(
			directory_module.normalise_hospital_name("Apollo Hospital"),
			directory_module.normalise_hospital_name("Apollo Hospitals"),
		)