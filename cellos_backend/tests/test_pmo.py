"""PMO dashboard: who may open it, and what the grid is made of.

No bench, no database, no HTTP. `frappe` supplies its exception classes; the
session user, `get_roles` and every repo call are stubbed, so what is under
test is the policy and the shaping, not the SQL.
"""

import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock

import frappe

from cellos_backend.domain import pmo as pmo_domain
from cellos_backend.services import pmo as pmo_service


class _FakeCache:
	"""In-memory SETNX, so the once-only guard can be tested without Redis."""

	def __init__(self):
		self._keys = set()

	def set(self, key, value, ex=None, nx=False):
		if nx and key in self._keys:
			return None
		self._keys.add(key)
		return True


class FakeFrappe:
	"""Just enough frappe for this service, with the real exceptions."""

	AuthenticationError = frappe.AuthenticationError
	PermissionError = frappe.PermissionError
	ValidationError = frappe.ValidationError

	def __init__(self, user, roles):
		self.session = SimpleNamespace(user=user)
		self._roles = list(roles)
		self._cache = _FakeCache()

	def get_roles(self, user=None):
		return list(self._roles)

	@property
	def cache(self):
		"""A stand-in for Redis with just the one call the guard makes.

		`set(..., nx=True)` returns True when it claimed the key and None when
		it was already taken - the same contract redis-py has, which is what
		makes the once-only guard atomic in production.
		"""
		return self._cache


HOSPITAL_ROWS = [
	{
		"name": "H-1",
		"customer_name": "Alpha Hospital",
		"custom_hospital_type": "Domestic",
		"custom_hospital_branch": "Mumbai",
		"custom_hospital_address": "Andheri East",
		"custom_hospital_subtype": "Public",
		"custom_public_subtype": "Government Hospital",
		"custom_private_subtype": "",
		"custom_stateprovince": "Maharashtra",
		"custom_postal_code": "400069",
		"custom_district": "Mumbai Suburban",
	},
	{
		"name": "H-2",
		"customer_name": "Beta Hospital",
		"custom_hospital_type": "International",
		"custom_hospital_branch": "",
		"custom_hospital_address": "",
		"custom_hospital_subtype": "",
		"custom_public_subtype": "",
		"custom_private_subtype": "",
		"custom_stateprovince": "",
		"custom_postal_code": "",
		"custom_district": "",
	},
]


class _Patches:
	"""Several patches behind one context manager.

	`portfolio` reads `directory_repo` for `can_create`, so that module has to
	be stubbed as well as `pmo_repo`. Bundling them keeps every call site at
	`with p1, p2:` instead of growing a third name.
	"""

	def __init__(self, *patchers):
		self._patchers = patchers
		self._stack = None

	def __enter__(self):
		self._stack = ExitStack()
		for patcher in self._patchers:
			self._stack.enter_context(patcher)
		return self

	def __exit__(self, *exc_info):
		return self._stack.__exit__(*exc_info)


def _patch(user, roles, **repo):
	"""Run the service as `user`, with every repo call mocked."""
	repo_mock = mock.Mock()
	repo_mock.hospital_rows.return_value = repo.get("hospital_rows", HOSPITAL_ROWS)
	repo_mock.addresses_for.return_value = repo.get("addresses", {})
	repo_mock.accredited_hospitals.return_value = repo.get("accredited", set())
	repo_mock.patient_counts_by_hospital.return_value = repo.get("counts", {})
	repo_mock.hospitals_for_patient.return_value = repo.get("by_patient", set())
	repo_mock.hospitals_for_doctor.return_value = repo.get("by_doctor", set())

	# Sections 2, 3 and 7.
	repo_mock.ACCREDITATION_FIELD = "laboratory_facility_is_accredited_by"
	repo_mock.hospital_display_name.return_value = repo.get("display_name", "Alpha Hospital")
	repo_mock.facility_for.return_value = repo.get("facility")
	repo_mock.doctors_at.return_value = repo.get("doctor_rows", [])
	repo_mock.patient_ids_by_doctor.return_value = repo.get("by_doctor", {}) if isinstance(repo.get("by_doctor"), dict) else {}
	repo_mock.inbound_counts.return_value = repo.get("inbound", {})
	repo_mock.infusion_counts.return_value = repo.get("infusions", {})
	repo_mock.doctor_names_at.return_value = repo.get("doctors_at", [])
	repo_mock.create_doctor.return_value = repo.get(
		"created_doctor", {"name": "DOC-NEW", "docstatus": 0, "user": ""}
	)

	# A repo that raises PermissionError, for the two doctypes PMO cannot read.
	if repo.get("gap_error"):
		repo_mock.gap_analysis_rows.side_effect = frappe.PermissionError("no")
	else:
		repo_mock.gap_analysis_rows.return_value = repo.get("gap_rows", [])
	if repo.get("infusions_error"):
		repo_mock.infusion_counts.side_effect = frappe.PermissionError("no")
	directory_mock = mock.Mock()
	directory_mock.can_create_hospital.return_value = repo.get("can_create", True)

	return (
		mock.patch.object(pmo_service, "frappe", FakeFrappe(user, roles)),
		_Patches(
			mock.patch.object(pmo_service, "pmo_repo", repo_mock),
			mock.patch.object(pmo_service, "directory_repo", directory_mock),
		),
		repo_mock,
	)


class RolePolicyTest(unittest.TestCase):
	def test_only_pmo_and_system_manager_are_admitted(self):
		self.assertEqual(pmo_domain.PMO_DASHBOARD_ROLES, frozenset({"PMO", "System Manager"}))

	def test_pmo_may_open(self):
		self.assertTrue(pmo_domain.may_open_pmo(["PMO"]))

	def test_system_manager_may_open(self):
		self.assertTrue(pmo_domain.may_open_pmo(["System Manager"]))

	def test_projects_manager_is_no_longer_admitted(self):
		"""Deliberate narrowing: 25 accounts hold it without holding PMO."""
		self.assertFalse(pmo_domain.may_open_pmo(["Projects Manager"]))

	def test_sales_user_is_refused(self):
		self.assertFalse(pmo_domain.may_open_pmo(["Sales User"]))

	def test_no_roles_is_refused_not_admitted(self):
		self.assertFalse(pmo_domain.may_open_pmo([]))
		self.assertFalse(pmo_domain.may_open_pmo(None))

	def test_one_matching_role_among_many_is_enough(self):
		self.assertTrue(pmo_domain.may_open_pmo(["Sales User", "Employee", "PMO"]))


class RequirePmoTest(unittest.TestCase):
	def _call(self, user, roles):
		p1, p2, repo = _patch(user, roles)
		with p1, p2:
			return pmo_service.portfolio(), repo

	def test_guest_is_refused(self):
		p1, p2, repo = _patch("Guest", ["PMO"])
		with p1, p2, self.assertRaises(frappe.AuthenticationError):
			pmo_service.portfolio()
		repo.hospital_rows.assert_not_called()

	def test_missing_session_user_is_refused(self):
		for user in (None, ""):
			p1, p2, _ = _patch(user, ["PMO"])
			with p1, p2, self.assertRaises(frappe.AuthenticationError):
				pmo_service.portfolio()

	def test_sales_user_is_refused_before_any_query(self):
		"""The refusal must precede the read, not filter its result."""
		p1, p2, repo = _patch("s@example.com", ["Sales User"])
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.portfolio()
		repo.hospital_rows.assert_not_called()
		repo.patient_counts_by_hospital.assert_not_called()

	def test_projects_manager_is_refused_before_any_query(self):
		p1, p2, repo = _patch("pm@example.com", ["Projects Manager"])
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.portfolio()
		repo.hospital_rows.assert_not_called()

	def test_pmo_is_admitted(self):
		payload, _ = self._call("p@example.com", ["PMO"])
		self.assertEqual(payload["total_hospitals"], 2)

	def test_system_manager_is_admitted(self):
		payload, _ = self._call("sm@example.com", ["System Manager"])
		self.assertEqual(payload["total_hospitals"], 2)


class PortfolioShapeTest(unittest.TestCase):
	def _portfolio(self, **repo):
		p1, p2, _ = _patch("p@example.com", ["PMO"], **repo)
		with p1, p2:
			return pmo_service.portfolio()

	def test_every_row_carries_the_grid_columns(self):
		row = self._portfolio()["items"][0]
		for key in ("id", "name", "branch", "hospital_type", "zone", "city", "district",
					"state", "pincode", "country", "subtype", "accredited", "patients"):
			self.assertIn(key, row)

	def test_branch_joins_the_two_customer_fields(self):
		self.assertEqual(self._portfolio()["items"][0]["branch"], "Mumbai - Andheri East")

	def test_a_blank_branch_still_renders_both_halves(self):
		self.assertEqual(self._portfolio()["items"][1]["branch"], "— - —")

	def test_subtype_appends_the_public_detail(self):
		self.assertEqual(self._portfolio()["items"][0]["subtype"], "Public — Government Hospital")

	def test_a_missing_subtype_is_a_dash(self):
		self.assertEqual(self._portfolio()["items"][1]["subtype"], "—")

	def test_zone_is_always_a_dash(self):
		"""custom_region is not a field on Customer; the column never had data."""
		self.assertEqual({r["zone"] for r in self._portfolio()["items"]}, {"—"})

	def test_address_wins_over_the_customer_fallback(self):
		payload = self._portfolio(addresses={"H-1": {"city": "Pune", "state": "MH",
													 "pincode": "411001", "country": "India"}})
		row = payload["items"][0]
		self.assertEqual(row["city"], "Pune")
		self.assertEqual(row["pincode"], "411001")
		self.assertEqual(row["country"], "India")

	def test_the_customer_fields_are_used_when_there_is_no_address(self):
		row = self._portfolio()["items"][0]
		self.assertEqual(row["city"], "Mumbai")
		self.assertEqual(row["state"], "Maharashtra")
		self.assertEqual(row["pincode"], "400069")

	def test_accredited_reflects_the_data_not_every_row(self):
		"""The old column said Yes for every hospital; this one does not."""
		payload = self._portfolio(accredited={"H-1"})
		self.assertEqual([r["accredited"] for r in payload["items"]], [True, False])

	def test_patient_counts_are_attached_per_hospital(self):
		payload = self._portfolio(counts={"H-1": 7})
		self.assertEqual(payload["items"][0]["patients"], 7)
		self.assertEqual(payload["items"][1]["patients"], 0)

	def test_total_patients_is_the_sum_of_the_rows(self):
		"""So the two cards cannot contradict each other the way the old pair did."""
		payload = self._portfolio(counts={"H-1": 7, "H-2": 5})
		self.assertEqual(payload["total_patients"], 12)
		self.assertEqual(payload["total_patients"], sum(r["patients"] for r in payload["items"]))

	def test_an_empty_portfolio_is_zeros_not_an_error(self):
		payload = self._portfolio(hospital_rows=[])
		self.assertEqual(payload["total_hospitals"], 0)
		self.assertEqual(payload["total_patients"], 0)
		self.assertEqual(payload["items"], [])


class HospitalSearchTest(unittest.TestCase):
	def _search(self, roles=("PMO",), **kwargs):
		repo_kwargs = {k: kwargs.pop(k) for k in ("by_patient", "by_doctor") if k in kwargs}
		p1, p2, repo = _patch("p@example.com", list(roles), **repo_kwargs)
		with p1, p2:
			return pmo_service.hospital_search(**kwargs), repo

	def test_a_patient_term_returns_hospital_ids_only(self):
		payload, _ = self._search(patient_id="PAT-001", by_patient={"H-2", "H-1"})
		self.assertEqual(payload["hospital_ids"], ["H-1", "H-2"])
		self.assertEqual(set(payload), {"patient_id", "doctor", "hospital_ids"})

	def test_a_doctor_term_returns_hospital_ids(self):
		payload, _ = self._search(doctor="Rao", by_doctor={"H-2"})
		self.assertEqual(payload["hospital_ids"], ["H-2"])

	def test_both_terms_intersect(self):
		"""The old page returned early and could never combine the two."""
		payload, _ = self._search(
			patient_id="PAT", doctor="Rao", by_patient={"H-1", "H-2"}, by_doctor={"H-2", "H-3"}
		)
		self.assertEqual(payload["hospital_ids"], ["H-2"])

	def test_no_match_is_an_empty_list_not_an_error(self):
		payload, _ = self._search(patient_id="nope", by_patient=set())
		self.assertEqual(payload["hospital_ids"], [])

	def test_neither_term_is_a_bad_request(self):
		with self.assertRaises(frappe.ValidationError):
			self._search()

	def test_whitespace_only_counts_as_absent(self):
		with self.assertRaises(frappe.ValidationError):
			self._search(patient_id="   ", doctor="")

	def test_an_over_long_term_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self._search(patient_id="x" * (pmo_service.MAX_TERM + 1))

	def test_search_is_refused_for_a_wrong_role_before_any_query(self):
		p1, p2, repo = _patch("s@example.com", ["Sales User"], by_patient={"H-1"})
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.hospital_search(patient_id="PAT-001")
		repo.hospitals_for_patient.assert_not_called()

	def test_search_is_refused_for_a_guest(self):
		p1, p2, _ = _patch("Guest", ["PMO"])
		with p1, p2, self.assertRaises(frappe.AuthenticationError):
			pmo_service.hospital_search(patient_id="PAT-001")


class CarriedOverFromTestServicesTest(unittest.TestCase):
	"""The four cases from the superseded PMO classes in test_services.py that
	the rest of this file did not already cover."""

	def test_hospital_admin_is_refused(self):
		p1, p2, repo = _patch("ha@example.com", ["Hospital Admin"])
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.portfolio()
		repo.hospital_rows.assert_not_called()

	def test_doctor_is_refused(self):
		p1, p2, repo = _patch("doc@example.com", ["Doctor"])
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.portfolio()
		repo.hospital_rows.assert_not_called()

	def test_the_refusal_names_the_user_and_roles(self):
		"""So a 403 in the log says who was refused and what they held."""
		p1, p2, _ = _patch("ha@example.com", ["Hospital Admin"])
		with p1, p2, self.assertRaises(frappe.PermissionError) as caught:
			pmo_service.require_pmo()
		self.assertIn("ha@example.com", str(caught.exception))
		self.assertIn("Hospital Admin", str(caught.exception))

	def test_every_lookup_is_one_bulk_call(self):
		"""The old page ran one Address query per hospital inside a loop."""
		p1, p2, repo = _patch("pmo@example.com", ["PMO"])
		with p1, p2:
			pmo_service.portfolio()
		repo.addresses_for.assert_called_once_with(["H-1", "H-2"])
		repo.patient_counts_by_hospital.assert_called_once_with(["H-1", "H-2"])
		self.assertEqual(repo.accredited_hospitals.call_count, 1)
		self.assertEqual(repo.hospital_rows.call_count, 1)


class SearchIsNotCappedTest(unittest.TestCase):
	"""A doctor search must return every match, not a page of them.

	Checked on the site: term 'a' matches 40 Healthcare Professional Profile
	rows across 20 distinct hospitals, and the repo returns all 20. This pins
	the contract so a stray `limit` cannot silently hide hospitals.
	"""

	def test_every_matching_hospital_is_returned(self):
		many = {"H-%d" % i for i in range(60)}
		p1, p2, _ = _patch("pmo@example.com", ["PMO"], by_doctor=many)
		with p1, p2:
			payload = pmo_service.hospital_search(doctor="a")
		self.assertEqual(len(payload["hospital_ids"]), 60)

	def test_the_repo_asks_for_every_row(self):
		"""ALL_ROWS, not Frappe's default page length."""
		from cellos_backend.repo import pmo as pmo_repo

		self.assertEqual(pmo_repo.ALL_ROWS, 0)


class HospitalDetailTest(unittest.TestCase):
	FACILITY = {
		"name": "HF-1",
		"laboratory_facility_is_accredited_by": "NABH",
		"does_the_hospital_have_a_bmt_unit": "Yes",
		"does_the_hospital_have_a_functional_icu": "No",
		"prior_experience_in_administering_car_t_cell_therapy": "Yes",
		"24hour_pharmacy_with_access_to_medications": "",
		"pharmacy_with_prompt_access_to_medications_adequate": "Yes",
		"does_the_hospital_have_refrigerator_with_a_temperature_monitor": "No",
	}

	def _detail(self, roles=("PMO",), **repo):
		p1, p2, mock_repo = _patch("p@example.com", list(roles), **repo)
		with p1, p2:
			return pmo_service.hospital_detail("H-1"), mock_repo

	def test_a_wrong_role_is_refused_before_any_read(self):
		p1, p2, repo = _patch("s@example.com", ["Sales User"])
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.hospital_detail("H-1")
		repo.hospital_display_name.assert_not_called()
		repo.facility_for.assert_not_called()

	def test_an_unknown_hospital_is_refused(self):
		p1, p2, repo = _patch("p@example.com", ["PMO"], display_name=None)
		with p1, p2, self.assertRaises(frappe.ValidationError):
			pmo_service.hospital_detail("H-NOPE")
		repo.facility_for.assert_not_called()

	def test_a_blank_hospital_is_refused(self):
		p1, p2, _ = _patch("p@example.com", ["PMO"])
		with p1, p2, self.assertRaises(frappe.ValidationError):
			pmo_service.hospital_detail("   ")

	def test_the_six_tags_are_returned_in_the_old_order(self):
		payload, _ = self._detail(facility=self.FACILITY)
		self.assertEqual(
			[t["label"] for t in payload["facility"]["tags"]],
			["BMT Unit", "ICU", "CAR-T Exp", "24hr Pharmacy", "CRS Meds", "-120°C Freezer"],
		)

	def test_only_yes_counts_as_present(self):
		payload, _ = self._detail(facility=self.FACILITY)
		self.assertEqual(
			[t["has"] for t in payload["facility"]["tags"]],
			[True, False, True, False, True, False],
		)

	def test_no_facility_still_returns_six_tags_all_false(self):
		payload, _ = self._detail(facility=None)
		self.assertFalse(payload["facility"]["exists"])
		self.assertEqual(payload["facility"]["count"], 0)
		self.assertEqual(len(payload["facility"]["tags"]), 6)
		self.assertEqual({t["has"] for t in payload["facility"]["tags"]}, {False})

	def test_gap_analysis_is_summarised_when_readable(self):
		payload, _ = self._detail(gap_rows=[{"name": "GA-1", "docstatus": 1}])
		self.assertEqual(
			payload["gap_analysis"], {"available": True, "count": 1, "submitted": True}
		)

	def test_a_draft_gap_analysis_is_not_submitted(self):
		payload, _ = self._detail(gap_rows=[{"name": "GA-1", "docstatus": 0}])
		self.assertFalse(payload["gap_analysis"]["submitted"])

	def test_no_permission_on_gap_analysis_degrades_that_section_only(self):
		"""PMO holds no Gap Analysis permission on this site. The facility half
		is still readable, so refusing the whole panel would hide data the
		caller is entitled to."""
		payload, _ = self._detail(facility=self.FACILITY, gap_error=True)
		self.assertEqual(payload["gap_analysis"]["available"], False)
		self.assertIsNone(payload["gap_analysis"]["count"])
		self.assertTrue(payload["facility"]["exists"])
		self.assertEqual(payload["facility"]["tags"][0]["has"], True)

	def test_accreditation_comes_from_the_facility_record(self):
		payload, _ = self._detail(facility=self.FACILITY)
		self.assertTrue(payload["accreditation"]["accredited"])
		self.assertEqual(payload["accreditation"]["body"], "NABH")

	def test_no_accreditation_body_means_not_accredited(self):
		payload, _ = self._detail(
			facility={**self.FACILITY, "laboratory_facility_is_accredited_by": ""}
		)
		self.assertFalse(payload["accreditation"]["accredited"])
		self.assertEqual(payload["accreditation"]["body"], "—")


class DoctorsTest(unittest.TestCase):
	ROWS = [
		{
			"name": "DOC-1",
			"name1": "Rao",
			"salutation": "Dr.",
			"qualification": "MD",
			"experience_in_years": 12,
		},
		{
			"name": "DOC-2",
			"name1": "Iyer",
			"salutation": "",
			"qualification": "",
			"experience_in_years": None,
		},
	]

	def _doctors(self, **repo):
		repo.setdefault("doctor_rows", self.ROWS)
		p1, p2, mock_repo = _patch("p@example.com", ["PMO"], **repo)
		with p1, p2:
			return pmo_service.doctors("H-1"), mock_repo

	def test_a_wrong_role_is_refused_before_any_read(self):
		p1, p2, repo = _patch("s@example.com", ["Sales User"])
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.doctors("H-1")
		repo.doctors_at.assert_not_called()

	def test_counts_are_attributed_per_doctor(self):
		payload, _ = self._doctors(
			by_doctor={"DOC-1": ["P1", "P2"], "DOC-2": ["P3"]},
			inbound={"P1": 1, "P2": 2, "P3": 5},
			infusions={"P1": 1, "P3": 4},
		)
		first, second = payload["items"]
		self.assertEqual((first["patients"], first["inbound"], first["infusions"]), (2, 3, 1))
		self.assertEqual((second["patients"], second["inbound"], second["infusions"]), (1, 5, 4))

	def test_no_patient_identifier_is_returned(self):
		"""Counts only. Patient ids are read to attribute them and dropped."""
		payload, _ = self._doctors(by_doctor={"DOC-1": ["P1"]}, inbound={"P1": 1})
		self.assertNotIn("P1", repr(payload))
		for item in payload["items"]:
			self.assertEqual(
				set(item),
				{
					"id",
					"display_name",
					"qualification",
					"experience_years",
					"patients",
					"inbound",
					"infusions",
				},
			)

	def test_the_display_name_joins_salutation_and_name(self):
		payload, _ = self._doctors()
		self.assertEqual(payload["items"][0]["display_name"], "Dr. Rao")
		self.assertEqual(payload["items"][1]["display_name"], "Iyer")

	def test_a_doctor_with_no_patients_is_zero_not_missing(self):
		payload, _ = self._doctors(by_doctor={})
		self.assertEqual([i["patients"] for i in payload["items"]], [0, 0])
		self.assertEqual([i["inbound"] for i in payload["items"]], [0, 0])

	def test_no_permission_on_cart_degrades_only_the_infusion_column(self):
		"""CarT Manufacturing is not granted to PMO. None means 'not permitted
		to know', which must not be shown as a zero."""
		payload, _ = self._doctors(
			by_doctor={"DOC-1": ["P1"]}, inbound={"P1": 2}, infusions_error=True
		)
		self.assertFalse(payload["infusions_available"])
		self.assertIsNone(payload["items"][0]["infusions"])
		self.assertEqual(payload["items"][0]["inbound"], 2)
		self.assertEqual(payload["items"][0]["patients"], 1)

	def test_the_patient_lookup_is_one_bulk_call(self):
		"""The old modal ran it twice per doctor - the same query, both times."""
		_, repo = self._doctors(by_doctor={"DOC-1": ["P1"], "DOC-2": ["P2"]})
		repo.patient_ids_by_doctor.assert_called_once_with(["DOC-1", "DOC-2"])
		self.assertEqual(repo.inbound_counts.call_count, 1)
		self.assertEqual(repo.infusion_counts.call_count, 1)

	def test_an_empty_hospital_is_an_empty_list_not_an_error(self):
		payload, _ = self._doctors(doctor_rows=[])
		self.assertEqual(payload["total"], 0)
		self.assertEqual(payload["items"], [])


class AccreditationLetterMetaTest(unittest.TestCase):
	def _meta(self, roles=("PMO",), **repo):
		p1, p2, mock_repo = _patch("p@example.com", list(roles), **repo)
		with p1, p2:
			return pmo_service.accreditation_letter_meta("H-1"), mock_repo

	def test_a_wrong_role_is_refused(self):
		p1, p2, _ = _patch("s@example.com", ["Sales User"])
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.accreditation_letter_meta("H-1")

	def test_available_only_when_an_accrediting_body_is_recorded(self):
		payload, _ = self._meta(facility={"laboratory_facility_is_accredited_by": "NABH"})
		self.assertTrue(payload["available"])
		self.assertEqual(payload["body"], "NABH")

	def test_not_available_without_a_body(self):
		payload, _ = self._meta(facility={"laboratory_facility_is_accredited_by": ""})
		self.assertFalse(payload["available"])

	def test_not_available_without_a_facility_record(self):
		payload, _ = self._meta(facility=None)
		self.assertFalse(payload["available"])

	def test_no_file_path_is_returned(self):
		"""The letter is streamed through the service; there is no URL to leak."""
		payload, _ = self._meta(facility={"laboratory_facility_is_accredited_by": "NABH"})
		blob = repr(payload).lower()
		for leak in ("/api/", "printview", "download_pdf", "/files/", "http"):
			self.assertNotIn(leak, blob)

	def test_the_filename_is_sanitised(self):
		payload, _ = self._meta(
			display_name="St. Mary" + chr(39) + "s / Alpha  Hospital",
			facility={"laboratory_facility_is_accredited_by": "NABH"},
		)
		self.assertEqual(payload["filename"], "Accreditation_Letter_St_Mary_s_Alpha_Hospital.pdf")


# --- writes -----------------------------------------------------------------

CUSTOMER_ROW = {
	"name": "H-1",
	"modified": "2026-12-29 10:00:00.000000",
	"customer_name": "Alpha Hospital",
	"custom_hospital_id_uhid": "UHID-1",
	"custom_hospital_type": "Domestic",
	"custom_hospital_subtype": "Public",
	"custom_public_subtype": "Government Hospital",
	"custom_private_subtype": "",
	"territory": "India",
	"custom_hospital_branch": "Mumbai",
	"custom_address_line_1": "1 Road",
	"custom_stateprovince": "Maharashtra",
	"custom_postal_code": "400001",
	"custom_district": "Mumbai Suburban",
}

ADDRESS_ROW = {
	"name": "ADDR-1",
	"modified": "2026-12-29 11:00:00.000000",
	"address_title": "Alpha Hospital",
	"address_type": "Billing",
	"address_line1": "1 Road",
	"address_line2": "",
	"city": "Mumbai",
	"county": "",
	"state": "Maharashtra",
	"country": "India",
	"pincode": "400001",
	"email_id": "a@example.com",
	"phone": "",
	"fax": "",
	"is_primary_address": 1,
	"is_shipping_address": 0,
}

GOOD_ADDRESS = {
	"address_type": "Billing",
	"address_line1": "2 New Road",
	"city": "Pune",
	"country": "India",
	"email_id": "new@example.com",
}


def _wpatch(user="p@example.com", roles=("PMO",), **repo):
	"""_patch, with the write-side repo calls stubbed too."""
	p1, p2, mock_repo = _patch(user, list(roles), **repo)
	mock_repo.ADDRESS_READ_FIELDS = tuple(ADDRESS_ROW)
	mock_repo.customer_for_edit.return_value = repo.get("customer", dict(CUSTOMER_ROW))
	mock_repo.addresses_for_hospital.return_value = repo.get("addresses", [dict(ADDRESS_ROW)])
	mock_repo.address_links.return_value = repo.get(
		"links", [{"link_doctype": "Customer", "link_name": "H-1"}]
	)
	mock_repo.update_customer.return_value = "2026-12-29 12:00:00.000000"
	mock_repo.update_address.return_value = "2026-12-29 12:00:00.000000"
	mock_repo.create_address.return_value = {
		"name": "ADDR-NEW",
		"modified": "2026-12-29 12:00:00.000000",
	}
	return p1, p2, mock_repo


FRESH = CUSTOMER_ROW["modified"]
ADDR_FRESH = ADDRESS_ROW["modified"]


class FieldAllowListTest(unittest.TestCase):
	def test_the_customer_list_is_exactly_what_was_agreed(self):
		self.assertEqual(
			pmo_domain.HOSPITAL_FIELDS,
			(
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
			),
		)

	def test_the_address_list_is_exactly_what_was_agreed(self):
		self.assertEqual(
			pmo_domain.ADDRESS_FIELDS,
			(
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
			),
		)

	def test_the_fields_that_must_never_be_editable_are_absent(self):
		for banned in (
			"name",
			"customer_group",
			"custom_hospital_id_uhid",
			"custom_hospital_address",
			"custom_type",
			"laboratory_facility_is_accredited_by",
			"custom_funding_categories_for_patients",
		):
			self.assertNotIn(banned, pmo_domain.HOSPITAL_FIELDS, banned)

	def test_address_links_are_not_editable(self):
		"""Rewriting links would let one hospital attach an address elsewhere."""
		self.assertNotIn("links", pmo_domain.ADDRESS_FIELDS)
		self.assertNotIn("address_title", pmo_domain.ADDRESS_FIELDS)

	def test_an_unknown_field_is_named_not_dropped(self):
		with self.assertRaises(pmo_domain.RejectedField) as caught:
			pmo_domain.take_allowed({"customer_name": "x", "sneaky": 1}, pmo_domain.HOSPITAL_FIELDS)
		self.assertIn("sneaky", str(caught.exception))

	def test_strings_are_trimmed(self):
		out = pmo_domain.take_allowed({"customer_name": "  Alpha  "}, pmo_domain.HOSPITAL_FIELDS)
		self.assertEqual(out["customer_name"], "Alpha")


class UpdateHospitalTest(unittest.TestCase):
	def _save(self, values, modified=FRESH, roles=("PMO",), **repo):
		p1, p2, mock_repo = _wpatch(roles=roles, **repo)
		with p1, p2:
			return pmo_service.update_hospital(
				hospital="H-1", values=values, modified=modified
			), mock_repo

	def test_an_allowed_role_can_save(self):
		payload, repo = self._save({"customer_name": "Alpha Renamed"})
		self.assertEqual(payload["fields"], ["customer_name"])
		repo.update_customer.assert_called_once_with("H-1", {"customer_name": "Alpha Renamed"})

	def test_system_manager_can_save(self):
		payload, _ = self._save({"customer_name": "Alpha"}, roles=("System Manager",))
		self.assertEqual(payload["id"], "H-1")

	def test_a_refused_role_cannot_save_and_writes_nothing(self):
		p1, p2, repo = _wpatch(roles=("Sales User",))
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.update_hospital(hospital="H-1", values={"customer_name": "x"},
										modified=FRESH)
		repo.update_customer.assert_not_called()

	def test_a_guest_cannot_save(self):
		p1, p2, repo = _wpatch(user="Guest")
		with p1, p2, self.assertRaises(frappe.AuthenticationError):
			pmo_service.update_hospital(hospital="H-1", values={"customer_name": "x"},
										modified=FRESH)
		repo.update_customer.assert_not_called()

	def test_an_unknown_field_is_refused_and_writes_nothing(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError) as caught:
			pmo_service.update_hospital(
				hospital="H-1", values={"customer_group": "Commercial"}, modified=FRESH
			)
		self.assertIn("customer_group", str(caught.exception))
		repo.update_customer.assert_not_called()

	def test_a_stale_save_is_refused_as_a_conflict(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(pmo_service.StaleRecord) as caught:
			pmo_service.update_hospital(
				hospital="H-1", values={"customer_name": "x"},
				modified="2020-01-01 00:00:00.000000",
			)
		self.assertIn("changed by someone else", str(caught.exception))
		repo.update_customer.assert_not_called()

	def test_a_missing_version_is_refused(self):
		"""No stamp means no guard; that must fail closed, not open."""
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(pmo_service.StaleRecord):
			pmo_service.update_hospital(hospital="H-1", values={"customer_name": "x"},
										modified=None)
		repo.update_customer.assert_not_called()

	def test_an_invalid_select_value_is_refused(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError) as caught:
			pmo_service.update_hospital(
				hospital="H-1", values={"custom_hospital_type": "Martian"}, modified=FRESH
			)
		self.assertIn("Hospital type", str(caught.exception))
		repo.update_customer.assert_not_called()

	def test_the_name_cannot_be_emptied(self):
		p1, p2, _ = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError):
			pmo_service.update_hospital(hospital="H-1", values={"customer_name": "   "},
										modified=FRESH)

	def test_switching_to_public_clears_the_private_detail(self):
		payload, repo = self._save(
			{"custom_hospital_subtype": "Public", "custom_private_subtype": "Cooperative"}
		)
		written = repo.update_customer.call_args[0][1]
		self.assertEqual(written["custom_private_subtype"], "")

	def test_an_empty_payload_is_refused(self):
		p1, p2, _ = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError):
			pmo_service.update_hospital(hospital="H-1", values={}, modified=FRESH)


class AddressWriteTest(unittest.TestCase):
	def test_an_allowed_role_can_add_an_address(self):
		p1, p2, repo = _wpatch()
		with p1, p2:
			payload = pmo_service.create_hospital_address(
				hospital="H-1", values=dict(GOOD_ADDRESS), request_id="t-1"
			)
		self.assertEqual(payload["id"], "ADDR-NEW")
		# The link is built server-side from the verified hospital.
		repo.create_address.assert_called_once()
		self.assertEqual(repo.create_address.call_args[0][0], "H-1")

	def test_a_refused_role_cannot_add(self):
		p1, p2, repo = _wpatch(roles=("Sales User",))
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.create_hospital_address(
				hospital="H-1", values=dict(GOOD_ADDRESS), request_id="t-1"
			)
		repo.create_address.assert_not_called()

	def test_required_fields_are_enforced_on_create(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError) as caught:
			pmo_service.create_hospital_address(
				hospital="H-1", values={"city": "Pune"}, request_id="t-2"
			)
		self.assertIn("address line1", str(caught.exception))
		repo.create_address.assert_not_called()

	def test_an_unknown_address_field_is_refused(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError) as caught:
			pmo_service.create_hospital_address(
				hospital="H-1", values={**GOOD_ADDRESS, "links": [{"x": 1}]},
				request_id="t-3",
			)
		self.assertIn("links", str(caught.exception))
		repo.create_address.assert_not_called()

	def test_a_bad_email_is_refused(self):
		p1, p2, _ = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError) as caught:
			pmo_service.create_hospital_address(
				hospital="H-1", values={**GOOD_ADDRESS, "email_id": "not-an-email"},
				request_id="t-4",
			)
		self.assertIn("valid email", str(caught.exception))

	def test_an_address_of_another_hospital_is_refused(self):
		"""Refused exactly as an unknown id is, so this cannot enumerate."""
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.update_hospital_address(
				hospital="H-1", address="ADDR-SOMEONE-ELSE",
				values={"city": "Pune"}, modified=ADDR_FRESH,
			)
		repo.update_address.assert_not_called()

	def test_an_edit_can_save(self):
		p1, p2, repo = _wpatch()
		with p1, p2:
			payload = pmo_service.update_hospital_address(
				hospital="H-1", address="ADDR-1", values={"city": "Pune"}, modified=ADDR_FRESH
			)
		self.assertEqual(payload["id"], "ADDR-1")
		repo.update_address.assert_called_once_with("ADDR-1", {"city": "Pune"})

	def test_a_stale_address_save_is_a_conflict(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(pmo_service.StaleRecord):
			pmo_service.update_hospital_address(
				hospital="H-1", address="ADDR-1", values={"city": "Pune"},
				modified="2020-01-01 00:00:00.000000",
			)
		repo.update_address.assert_not_called()

	def test_a_shared_address_is_refused_until_confirmed(self):
		shared_links = [
			{"link_doctype": "Customer", "link_name": "H-1"},
			{"link_doctype": "Supplier", "link_name": "SUP-9"},
		]
		p1, p2, repo = _wpatch(links=shared_links)
		with p1, p2, self.assertRaises(frappe.ValidationError) as caught:
			pmo_service.update_hospital_address(
				hospital="H-1", address="ADDR-1", values={"city": "Pune"}, modified=ADDR_FRESH
			)
		self.assertIn("Supplier SUP-9", str(caught.exception))
		repo.update_address.assert_not_called()

	def test_a_shared_address_saves_once_confirmed(self):
		shared_links = [
			{"link_doctype": "Customer", "link_name": "H-1"},
			{"link_doctype": "Supplier", "link_name": "SUP-9"},
		]
		p1, p2, repo = _wpatch(links=shared_links)
		with p1, p2:
			payload = pmo_service.update_hospital_address(
				hospital="H-1", address="ADDR-1", values={"city": "Pune"},
				modified=ADDR_FRESH, confirm_shared=1,
			)
		self.assertTrue(payload["was_shared"])
		repo.update_address.assert_called_once()

	def test_checkbox_strings_cannot_sneak_through_as_true(self):
		p1, p2, repo = _wpatch()
		with p1, p2:
			pmo_service.update_hospital_address(
				hospital="H-1", address="ADDR-1",
				values={"is_primary_address": "false"}, modified=ADDR_FRESH,
			)
		self.assertEqual(repo.update_address.call_args[0][1]["is_primary_address"], 0)


class HospitalForEditTest(unittest.TestCase):
	def test_modified_is_returned_per_record(self):
		p1, p2, _ = _wpatch()
		with p1, p2:
			payload = pmo_service.hospital_for_edit("H-1")
		self.assertEqual(payload["customer"]["modified"], FRESH)
		self.assertEqual(payload["addresses"][0]["modified"], ADDR_FRESH)

	def test_only_allow_listed_values_are_offered_to_the_form(self):
		p1, p2, _ = _wpatch()
		with p1, p2:
			payload = pmo_service.hospital_for_edit("H-1")
		self.assertEqual(set(payload["customer"]["values"]), set(pmo_domain.HOSPITAL_FIELDS))
		self.assertIn("custom_hospital_id_uhid", payload["customer"]["readonly"])

	def test_sharing_is_reported_so_the_form_can_warn_up_front(self):
		p1, p2, _ = _wpatch(links=[
			{"link_doctype": "Customer", "link_name": "H-1"},
			{"link_doctype": "Supplier", "link_name": "SUP-9"},
		])
		with p1, p2:
			payload = pmo_service.hospital_for_edit("H-1")
		self.assertTrue(payload["addresses"][0]["shared"])
		self.assertEqual(payload["addresses"][0]["shared_with"],
						 [{"doctype": "Supplier", "name": "SUP-9"}])

	def test_a_refused_role_gets_nothing(self):
		p1, p2, repo = _wpatch(roles=("Sales User",))
		with p1, p2, self.assertRaises(frappe.PermissionError):
			pmo_service.hospital_for_edit("H-1")
		repo.customer_for_edit.assert_not_called()


class CanCreateTest(unittest.TestCase):
	"""can_create must agree with what the create endpoint actually does.

	Measured on site_local: a PMO-only account calling create_hospital gets
	403, because that endpoint resolves a hospital-dashboard scope first and
	PMO has none. Frappe's bare has_permission said True - PMO does hold
	create on Customer - so reporting that alone offered a button that would
	then be refused.
	"""

	def _can(self, user, roles, frappe_allows=True):
		p1, p2, _ = _patch(user, list(roles), can_create=frappe_allows)
		with p1, p2:
			return pmo_service.may_create_hospital()

	def test_system_manager_may(self):
		self.assertTrue(self._can("sm@example.com", ["System Manager"]))

	def test_administrator_may(self):
		self.assertTrue(self._can("Administrator", []))

	def test_pmo_may_not_even_though_frappe_would_allow_it(self):
		self.assertFalse(self._can("p@example.com", ["PMO"], frappe_allows=True))

	def test_frappe_still_has_the_final_say(self):
		"""Role alone is not enough if Frappe would refuse the create."""
		self.assertFalse(self._can("sm@example.com", ["System Manager"], frappe_allows=False))


class DerivedAddressPreviewTest(unittest.TestCase):
	"""The Server Script rebuilds custom_hospital_address on every save, so the
	form previews what it is about to make of it. The script is not modified."""

	def test_the_rule_matches_the_server_script(self):
		self.assertEqual(
			pmo_domain.rebuild_hospital_address({
				"custom_address_line_1": "1 Road",
				"custom_district": "D",
				"custom_hospital_branch": "B",
				"custom_stateprovince": "S",
				"custom_postal_code": "P",
			}),
			"1 Road\nD\nB\nS - P",
		)

	def test_state_without_postal(self):
		self.assertEqual(
			pmo_domain.rebuild_hospital_address({"custom_stateprovince": "S"}), "S"
		)

	def test_postal_without_state(self):
		self.assertEqual(
			pmo_domain.rebuild_hospital_address({"custom_postal_code": "P"}), "P"
		)

	def test_nothing_in_means_empty(self):
		self.assertEqual(pmo_domain.rebuild_hospital_address({}), "")

	def test_the_derived_field_is_never_editable(self):
		self.assertNotIn("custom_hospital_address", pmo_domain.HOSPITAL_FIELDS)

	def test_the_edit_payload_carries_stored_and_rebuilt(self):
		p1, p2, _ = _wpatch(customer={**CUSTOMER_ROW,
									  "custom_hospital_address": "old text"})
		with p1, p2:
			payload = pmo_service.hospital_for_edit("H-1")
		self.assertEqual(payload["derived_address"]["stored"], "old text")
		self.assertEqual(
			payload["derived_address"]["rebuilt"],
			"1 Road\nMumbai Suburban\nMumbai\nMaharashtra - 400001",
		)


class OnceOnlyGuardTest(unittest.TestCase):
	"""A create has no `modified` to collide on, so a request id is what makes
	a second submission recognisable."""

	def test_a_create_without_a_request_id_is_refused(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError) as caught:
			pmo_service.create_hospital_address(hospital="H-1", values=dict(GOOD_ADDRESS))
		self.assertIn("request id", str(caught.exception))
		repo.create_address.assert_not_called()

	def test_a_doctor_without_a_request_id_is_refused(self):
		p1, p2, repo = _wpatch()
		with p1, p2, self.assertRaises(frappe.ValidationError):
			pmo_service.create_doctor(
				hospital="H-1",
				values={"salutation": "Dr.", "name1": "Rao", "qualification": "MD"},
			)
		repo.create_doctor.assert_not_called()

	def test_the_id_is_claimed_only_once_the_write_will_happen(self):
		"""A validation failure must not burn the id, or the corrected retry
		would be refused as a repeat."""
		p1, p2, repo = _wpatch()
		with p1, p2:
			with self.assertRaises(frappe.ValidationError):
				pmo_service.create_doctor(
					hospital="H-1", values={"salutation": "Dr."}, request_id="same"
				)
			# Same id, now with a valid payload: it must go through.
			pmo_service.create_doctor(
				hospital="H-1",
				values={"salutation": "Dr.", "name1": "Rao", "qualification": "MD"},
				request_id="same",
			)
		repo.create_doctor.assert_called_once()


class EndpointSignatureTest(unittest.TestCase):
	def test_portfolio_accepts_no_arguments(self):
		import inspect

		from cellos_backend.api.v1 import pmo as pmo_api

		self.assertEqual(list(inspect.signature(pmo_api.portfolio.__wrapped__).parameters), [])

	def test_hospital_search_accepts_only_the_two_search_terms(self):
		"""No user, no role, no hospital id a caller could supply."""
		import inspect

		from cellos_backend.api.v1 import pmo as pmo_api

		self.assertEqual(
			list(inspect.signature(pmo_api.hospital_search.__wrapped__).parameters),
			["patient_id", "doctor"],
		)


if __name__ == "__main__":
	unittest.main()
