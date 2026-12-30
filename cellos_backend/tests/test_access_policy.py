"""Access policy for the hospital dashboard, stated as tests.

These are deliberately about the *policy* rather than the plumbing, which
test_services.py already covers. They exist so that the four decisions behind
the rebuild cannot be undone by accident:

* only Administrator and System Manager are unrestricted;
* Doctor and Hospital Admin see only the hospitals they are linked to;
* every other role is refused, rather than handed an empty page;
* a linked role with no links sees nothing, which is not the same as a refusal.

Patient data is involved, so each case asserts the refusal happens *before* any
repo call. A service that queried first and filtered afterwards would pass a
test that only inspected the return value.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from cellos_backend.repo import directory as directory_module
from cellos_backend.services import dashboard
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


class _PolicyCase(unittest.TestCase):
	"""One caller, mocked repos, and a record of what was asked of them."""

	#: Two hospitals that must never see each other.
	H1 = "DEL-AID-01"
	H2 = "BAN-ALP-01"

	def _enter(self, user, roles, profiles=(), contacts=(), doctor=None):
		self.patients_repo = mock.Mock()
		self.patients_repo.PHYSICIAN_FIELD = "custom_treating_physician_name"

		self.directory_repo = mock.Mock()
		self.directory_repo.FUNDING_FIELD = directory_module.FUNDING_FIELD
		self.directory_repo.get_doctor.return_value = doctor
		self.directory_repo.list_hospitals.return_value = []
		self.directory_repo.list_doctors.return_value = []

		self.scope_repo = mock.Mock()
		self.scope_repo.hospitals_from_profiles.return_value = list(profiles)
		self.scope_repo.hospitals_from_facility_contacts.return_value = list(contacts)

		self.scope_directory = mock.Mock()
		self.scope_directory.get_doctor.return_value = doctor

		self._patches = [
			mock.patch.object(scope_service, "frappe", FakeFrappe(user, roles)),
			mock.patch.object(scope_service, "scope_repo", self.scope_repo),
			mock.patch.object(scope_service, "directory_repo", self.scope_directory),
			mock.patch.object(dashboard, "patients_repo", self.patients_repo),
			mock.patch.object(dashboard, "directory_repo", self.directory_repo),
		]
		for p in self._patches:
			p.start()
		self.addCleanup(lambda: [p.stop() for p in self._patches])

	def assert_no_patient_read(self):
		"""Nothing about a patient may be fetched on a refused request."""
		self.assertFalse(self.patients_repo.method_calls, self.patients_repo.method_calls)


class UnrestrictedIsTwoPrincipalsTest(_PolicyCase):
	"""Decision: only Administrator and System Manager are unrestricted."""

	def test_administrator_is_unrestricted(self):
		self._enter("Administrator", [])
		dashboard.list_hospitals()
		self.directory_repo.list_hospitals.assert_called_once_with(None)

	def test_system_manager_is_unrestricted(self):
		self._enter("sm@example.com", ["System Manager"])
		dashboard.list_hospitals()
		self.directory_repo.list_hospitals.assert_called_once_with(None)

	def test_pmo_alone_is_refused_on_hospital_data(self):
		"""Changed deliberately: PMO used to be unrestricted here."""
		self._enter("pmo@example.com", ["PMO"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_hospitals()
		self.directory_repo.list_hospitals.assert_not_called()
		self.assert_no_patient_read()

	def test_pmo_plus_hospital_admin_is_scoped_not_unrestricted(self):
		"""Most PMO accounts on this site also hold Hospital Admin."""
		self._enter("both@example.com", ["PMO", "Hospital Admin"], profiles=[self.H1])
		dashboard.list_hospitals()
		self.directory_repo.list_hospitals.assert_called_once_with([self.H1])

	def test_pmo_cannot_reach_another_hospital_metrics(self):
		self._enter("both@example.com", ["PMO", "Hospital Admin"], profiles=[self.H1])
		with self.assertRaises(frappe.PermissionError):
			dashboard.hospital_metrics(self.H2)
		self.assert_no_patient_read()


class WrongRoleTest(_PolicyCase):
	"""Decision: Sales User gets no access; unknown roles are refused."""

	def test_sales_user_is_refused(self):
		self._enter("sales@example.com", ["Sales User"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_hospitals()
		self.assert_no_patient_read()

	def test_sales_user_cannot_reach_metrics(self):
		self._enter("sales@example.com", ["Sales User"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.hospital_metrics(self.H1)
		self.assert_no_patient_read()

	def test_sales_user_cannot_reach_patients(self):
		self._enter("sales@example.com", ["Sales User"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_patients("DR-0001")
		self.assert_no_patient_read()

	def test_a_user_with_no_roles_is_refused_not_emptied(self):
		self._enter("nobody@example.com", [])
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_hospitals()

	def test_sales_user_who_is_also_a_doctor_is_scoped(self):
		"""The refusal is about having no scope, not about holding Sales User."""
		self._enter("s@example.com", ["Sales User", "Doctor"], profiles=[self.H1])
		dashboard.list_hospitals()
		self.directory_repo.list_hospitals.assert_called_once_with([self.H1])


class TwoHospitalsCannotSeeEachOtherTest(_PolicyCase):
	"""The core requirement: H1 and H2 are sealed from one another."""

	def test_hospital_admin_at_h1_is_refused_h2_metrics(self):
		self._enter("ha1@example.com", ["Hospital Admin"], profiles=[self.H1])
		with self.assertRaises(frappe.PermissionError):
			dashboard.hospital_metrics(self.H2)
		self.assert_no_patient_read()

	def test_hospital_admin_at_h2_is_refused_h1_metrics(self):
		self._enter("ha2@example.com", ["Hospital Admin"], profiles=[self.H2])
		with self.assertRaises(frappe.PermissionError):
			dashboard.hospital_metrics(self.H1)
		self.assert_no_patient_read()

	def test_hospital_admin_at_h1_is_refused_h2_doctors(self):
		self._enter("ha1@example.com", ["Hospital Admin"], profiles=[self.H1])
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_doctors(self.H2)
		self.directory_repo.list_doctors.assert_not_called()

	def test_doctor_at_h1_is_refused_a_doctor_at_h2(self):
		self._enter(
			"dr1@example.com",
			["Doctor"],
			profiles=[self.H1],
			doctor={"name": "DR-H2", "customer": self.H2, "name1": "Two"},
		)
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_patients("DR-H2")
		self.assert_no_patient_read()

	def test_each_hospital_only_ever_asks_for_its_own(self):
		"""Both directions, so neither is passing by luck of the mock."""
		for user, own in (("ha1@example.com", self.H1), ("ha2@example.com", self.H2)):
			with self.subTest(user=user):
				self._enter(user, ["Hospital Admin"], profiles=[own])
				dashboard.list_hospitals()
				self.directory_repo.list_hospitals.assert_called_once_with([own])
				for p in self._patches:
					p.stop()

	def test_a_shared_physician_still_only_exposes_the_callers_hospital(self):
		"""A doctor working at both must not become a bridge between them."""
		self._enter(
			"ha1@example.com",
			["Hospital Admin"],
			profiles=[self.H1],
			doctor={"name": "DR-BOTH", "customer": self.H1, "name1": "Shared"},
		)
		self.patients_repo.patient_names.return_value = []
		self.patients_repo.list_patients_page.return_value = []
		self.patients_repo.count_clinically_feasible.return_value = 0
		self.patients_repo.count_enrolled.return_value = 0
		self.patients_repo.count_scheduled.return_value = 0
		self.patients_repo.latest_leukapheresis_dates.return_value = {}
		self.patients_repo.pipeline_docs.return_value = {}
		self.directory_repo.get_hospital_name.return_value = "Hospital One"

		dashboard.list_patients("DR-BOTH")

		# Every patient query carries the caller's hospitals, never None.
		self.assertEqual(
			self.patients_repo.patient_names.call_args.kwargs["hospitals"], [self.H1]
		)
		self.assertEqual(
			self.patients_repo.list_patients_page.call_args.kwargs["hospitals"], [self.H1]
		)


class IdTamperingTest(_PolicyCase):
	"""A hospital id from the browser is never trusted."""

	def test_an_unknown_hospital_is_refused_like_someone_elses(self):
		"""Same answer either way, so this cannot enumerate hospitals."""
		self._enter("ha1@example.com", ["Hospital Admin"], profiles=[self.H1])

		with self.assertRaises(frappe.PermissionError) as unknown:
			dashboard.hospital_metrics("NO-SUCH-HOSPITAL")
		with self.assertRaises(frappe.PermissionError) as other:
			dashboard.hospital_metrics(self.H2)

		self.assertEqual(type(unknown.exception), type(other.exception))
		self.assert_no_patient_read()

	def test_an_empty_hospital_id_is_a_bad_request(self):
		self._enter("ha1@example.com", ["Hospital Admin"], profiles=[self.H1])
		with self.assertRaises(frappe.ValidationError):
			dashboard.hospital_metrics("")

	def test_an_unknown_doctor_id_never_reaches_a_patient_query(self):
		self._enter("ha1@example.com", ["Hospital Admin"], profiles=[self.H1], doctor=None)
		with self.assertRaises(frappe.ValidationError):
			dashboard.list_patients("DR-MADE-UP")
		self.assert_no_patient_read()


class NoLinkMeansNoDataTest(_PolicyCase):
	"""A linked role with no links sees nothing -- and is not refused."""

	def test_hospital_admin_with_no_links_gets_an_empty_list(self):
		self._enter("new@example.com", ["Hospital Admin"])
		out = dashboard.list_hospitals()
		# The empty list is passed through, never collapsed to None, which the
		# repo would read as "no restriction".
		self.directory_repo.list_hospitals.assert_called_once_with([])
		self.assertEqual(out["total"], 0)

	def test_hospital_admin_with_no_links_is_refused_every_hospital(self):
		self._enter("new@example.com", ["Hospital Admin"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.hospital_metrics(self.H1)
		self.assert_no_patient_read()

	def test_doctor_with_no_links_is_refused_every_hospital(self):
		self._enter("newdr@example.com", ["Doctor"])
		with self.assertRaises(frappe.PermissionError):
			dashboard.list_doctors(self.H1)
		self.directory_repo.list_doctors.assert_not_called()


if __name__ == "__main__":
	unittest.main()
